-- =====================================================================
--  Pembaruan Smart Campus — Pin & Pengumuman Dosen
--  Jalankan SETELAH schema.sql dan schema_chat.sql.
--  Idempoten (aman dijalankan berulang kali).
-- =====================================================================
USE kampus_notif;

-- 1. Kolom notifications.is_pinned (pengumuman penting disematkan)
SET @ada_pin := (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = 'kampus_notif' AND TABLE_NAME = 'notifications' AND COLUMN_NAME = 'is_pinned'
);
SET @sql_pin := IF(@ada_pin = 0,
    'ALTER TABLE notifications ADD COLUMN is_pinned TINYINT(1) NOT NULL DEFAULT 0 AFTER data',
    'SELECT ''kolom is_pinned sudah ada'' AS info');
PREPARE stmt_pin FROM @sql_pin;
EXECUTE stmt_pin;
DEALLOCATE PREPARE stmt_pin;

-- 2. Kolom notifications.created_by (id user dosen/admin pengirim dari aplikasi)
SET @ada_creator := (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = 'kampus_notif' AND TABLE_NAME = 'notifications' AND COLUMN_NAME = 'created_by'
);
SET @sql_creator := IF(@ada_creator = 0,
    'ALTER TABLE notifications ADD COLUMN created_by INT NULL AFTER is_pinned, ADD CONSTRAINT fk_notifications_creator FOREIGN KEY (created_by) REFERENCES users (id) ON DELETE SET NULL',
    'SELECT ''kolom created_by sudah ada'' AS info');
PREPARE stmt_creator FROM @sql_creator;
EXECUTE stmt_creator;
DEALLOCATE PREPARE stmt_creator;
