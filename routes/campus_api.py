"""[Smart Campus] API Pengumuman Khusus Dosen & Admin dari Aplikasi Flutter.

Semua endpoint wajib header:
    Authorization: Bearer <Firebase ID Token>
dan hanya bisa diakses oleh user dengan role `dosen` atau `admin`.

| Method | Endpoint                          | Fungsi                                             |
|--------|-----------------------------------|----------------------------------------------------|
| GET    | /api/me/announcements/targets     | daftar prodi & angkatan yang tersedia              |
| GET    | /api/me/announcements             | riwayat pengumuman yang dikirim user ini           |
| POST   | /api/me/announcements             | kirim pengumuman ke semua / prodi / angkatan       |
| GET    | /api/me/announcements/<id>        | detail penerima & status baca mahasiswa            |
| PATCH  | /api/me/announcements/<id>/pin    | sematkan / lepas sematan pengumuman                |
"""
import json
from functools import wraps

from flask import Blueprint, g, request

from auth import require_firebase_user
from db import execute, query_all, query_one
from push import push_to_users
from responses import error, ok
from routes.helpers import clean_notification

bp = Blueprint("campus_api", __name__, url_prefix="/api/me/announcements")

ALLOWED_CATEGORIES = ("umum", "akademik", "tugas", "ujian", "darurat")
ALLOWED_SCOPES = ("all", "prodi", "angkatan")


def _require_lecturer(view):
    @wraps(view)
    @require_firebase_user
    def wrapper(*args, **kwargs):
        if g.user is None:
            return error(
                "User belum terdaftar. Panggil POST /api/me/login terlebih dahulu.",
                404,
            )
        if g.user.get("role") not in ("dosen", "admin"):
            return error(
                "Fitur ini khusus akun dengan role dosen atau admin.",
                403,
            )
        return view(*args, **kwargs)

    return wrapper


@bp.get("/targets")
@_require_lecturer
def announcement_targets():
    prodi_rows = query_all(
        "SELECT prodi, COUNT(*) AS total FROM users "
        "WHERE is_active = 1 AND prodi IS NOT NULL AND prodi <> '' "
        "GROUP BY prodi ORDER BY prodi"
    )
    angkatan_rows = query_all(
        "SELECT angkatan, COUNT(*) AS total FROM users "
        "WHERE is_active = 1 AND angkatan IS NOT NULL "
        "GROUP BY angkatan ORDER BY angkatan DESC"
    )
    total_active = query_one("SELECT COUNT(*) AS total FROM users WHERE is_active = 1")[
        "total"
    ]
    return ok(
        {
            "total_active": int(total_active),
            "prodi": [
                {"name": r["prodi"], "total": int(r["total"])} for r in prodi_rows
            ],
            "angkatan": [
                {"year": int(r["angkatan"]), "total": int(r["total"])}
                for r in angkatan_rows
            ],
        }
    )


@bp.get("")
@_require_lecturer
def list_announcements():
    limit = min(max(request.args.get("limit", 30, type=int), 1), 100)
    is_admin = g.user.get("role") == "admin"
    if is_admin:
        rows = query_all(
            "SELECT n.id, n.target_type, n.target, n.title, n.body, n.image_url, "
            "n.data, n.is_pinned, n.created_by, n.sent_count, n.failed_count, n.created_at, "
            "COALESCE(u.name, u.email) AS sender_name, "
            "COUNT(r.id) AS recipient_count, COALESCE(SUM(r.is_read), 0) AS read_count "
            "FROM notifications n "
            "LEFT JOIN users u ON u.id = n.created_by "
            "LEFT JOIN notification_recipients r ON r.notification_id = n.id "
            "GROUP BY n.id ORDER BY n.is_pinned DESC, n.created_at DESC, n.id DESC LIMIT %s",
            (limit,),
        )
    else:
        rows = query_all(
            "SELECT n.id, n.target_type, n.target, n.title, n.body, n.image_url, "
            "n.data, n.is_pinned, n.created_by, n.sent_count, n.failed_count, n.created_at, "
            "COALESCE(u.name, u.email) AS sender_name, "
            "COUNT(r.id) AS recipient_count, COALESCE(SUM(r.is_read), 0) AS read_count "
            "FROM notifications n "
            "LEFT JOIN users u ON u.id = n.created_by "
            "LEFT JOIN notification_recipients r ON r.notification_id = n.id "
            "WHERE n.created_by = %s "
            "GROUP BY n.id ORDER BY n.is_pinned DESC, n.created_at DESC, n.id DESC LIMIT %s",
            (g.user["id"], limit),
        )

    items = []
    for r in rows:
        item = clean_notification(r)
        item["is_pinned"] = bool(r.get("is_pinned"))
        item["recipient_count"] = int(r.get("recipient_count") or 0)
        item["read_count"] = int(r.get("read_count") or 0)
        items.append(item)
    return ok(items)


@bp.post("")
@_require_lecturer
def create_announcement():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return error("Body harus JSON object", 400)

    title = str(body.get("title", "")).strip()
    text = str(body.get("body", "")).strip()
    category = str(body.get("category", "umum")).strip().lower()
    scope = str(body.get("target_scope", "all")).strip().lower()
    prodi = str(body.get("prodi") or "").strip()
    raw_angkatan = body.get("angkatan")
    is_pinned = bool(body.get("is_pinned", False))

    errors = {}
    if not title:
        errors["title"] = "Judul pengumuman wajib diisi"
    elif len(title) > 255:
        errors["title"] = "Judul maksimal 255 karakter"
    if not text:
        errors["body"] = "Isi pengumuman wajib diisi"
    if category not in ALLOWED_CATEGORIES:
        errors["category"] = f"Kategori harus salah satu dari {', '.join(ALLOWED_CATEGORIES)}"
    if scope not in ALLOWED_SCOPES:
        errors["target_scope"] = f"Target harus salah satu dari {', '.join(ALLOWED_SCOPES)}"
    if scope == "prodi" and not prodi:
        errors["prodi"] = "Program studi tujuan wajib dipilih"

    angkatan = None
    if scope == "angkatan":
        try:
            angkatan = int(raw_angkatan)
        except (TypeError, ValueError):
            errors["angkatan"] = "Angkatan tujuan wajib berupa tahun"

    if errors:
        return error("Data tidak valid", 422, errors)

    # Tentukan daftar penerima aktif
    if scope == "prodi":
        rec_rows = query_all(
            "SELECT id FROM users WHERE is_active = 1 AND prodi = %s", (prodi,)
        )
        target_label = f"prodi:{prodi}"
    elif scope == "angkatan":
        rec_rows = query_all(
            "SELECT id FROM users WHERE is_active = 1 AND angkatan = %s", (angkatan,)
        )
        target_label = f"angkatan:{angkatan}"
    else:
        rec_rows = query_all("SELECT id FROM users WHERE is_active = 1")
        target_label = None

    recipient_ids = [r["id"] for r in rec_rows]
    if not recipient_ids:
        return error("Tidak ada penerima aktif untuk target yang dipilih", 404)

    sender_name = g.user.get("name") or g.user.get("email")
    extra_data = {
        "kategori": category,
        "target_scope": scope,
        "pengirim": sender_name,
    }
    if scope == "prodi":
        extra_data["prodi"] = prodi
    elif scope == "angkatan":
        extra_data["angkatan"] = str(angkatan)

    notif_id = execute(
        "INSERT INTO notifications (target_type, target, title, body, data, is_pinned, created_by) "
        "VALUES ('all', %s, %s, %s, %s, %s, %s)",
        (
            target_label,
            title,
            text,
            json.dumps(extra_data, ensure_ascii=False),
            1 if is_pinned else 0,
            g.user["id"],
        ),
    )

    for uid in recipient_ids:
        execute(
            "INSERT INTO notification_recipients (notification_id, user_id) VALUES (%s, %s)",
            (notif_id, uid),
        )

    # Pengirim sendiri tidak wajib dapat push jika termasuk penerima, tapi tetap tercatat di kotak masuk
    push_targets = [uid for uid in recipient_ids if uid != g.user["id"]]
    push_summary = push_to_users(
        push_targets,
        data={**extra_data, "notification_id": notif_id},
        title=title,
        body=text[:150],
    )
    execute(
        "UPDATE notifications SET sent_count = %s, failed_count = %s, fcm_response = %s WHERE id = %s",
        (
            push_summary["sent"],
            push_summary["failed"],
            json.dumps(push_summary, ensure_ascii=False),
            notif_id,
        ),
    )

    return ok(
        {
            "id": notif_id,
            "title": title,
            "body": text,
            "category": category,
            "is_pinned": is_pinned,
            "recipient_count": len(recipient_ids),
            "push": push_summary,
        },
        "Pengumuman berhasil dikirim",
        201,
    )


@bp.get("/<int:notif_id>")
@_require_lecturer
def announcement_detail(notif_id):
    row = query_one(
        "SELECT n.id, n.target_type, n.target, n.title, n.body, n.image_url, "
        "n.data, n.is_pinned, n.created_by, n.sent_count, n.failed_count, n.created_at, "
        "COALESCE(u.name, u.email) AS sender_name "
        "FROM notifications n LEFT JOIN users u ON u.id = n.created_by WHERE n.id = %s",
        (notif_id,),
    )
    if row is None:
        return error("Pengumuman tidak ditemukan", 404)
    if g.user.get("role") != "admin" and row.get("created_by") != g.user["id"]:
        return error("Anda tidak memiliki akses ke pengumuman ini", 403)

    notif = clean_notification(row)
    notif["is_pinned"] = bool(row.get("is_pinned"))
    recipients = query_all(
        "SELECT u.id AS user_id, u.name, u.email, u.nim, u.prodi, u.photo_url, "
        "r.is_read, r.read_at "
        "FROM notification_recipients r JOIN users u ON u.id = r.user_id "
        "WHERE r.notification_id = %s ORDER BY r.is_read DESC, COALESCE(u.name, u.email)",
        (notif_id,),
    )
    for rec in recipients:
        rec["is_read"] = bool(rec["is_read"])
    notif["recipients"] = recipients
    notif["recipient_count"] = len(recipients)
    notif["read_count"] = sum(1 for rec in recipients if rec["is_read"])
    return ok(notif)


@bp.patch("/<int:notif_id>/pin")
@_require_lecturer
def toggle_pin(notif_id):
    row = query_one(
        "SELECT id, is_pinned, created_by FROM notifications WHERE id = %s",
        (notif_id,),
    )
    if row is None:
        return error("Pengumuman tidak ditemukan", 404)
    if g.user.get("role") != "admin" and row.get("created_by") != g.user["id"]:
        return error("Anda tidak bisa mengubah sematan pengumuman milik user lain", 403)

    body = request.get_json(silent=True) or {}
    if "is_pinned" in body:
        new_val = 1 if bool(body["is_pinned"]) else 0
    else:
        new_val = 0 if row["is_pinned"] else 1

    execute(
        "UPDATE notifications SET is_pinned = %s WHERE id = %s",
        (new_val, notif_id),
    )
    return ok(
        {"id": notif_id, "is_pinned": bool(new_val)},
        "Pengumuman disematkan" if new_val else "Sematan pengumuman dilepas",
    )
