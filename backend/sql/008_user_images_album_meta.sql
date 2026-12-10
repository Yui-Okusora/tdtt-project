-- Bổ sung metadata thư viện (tên ảnh, phong cách, số người, pose) cho bảng user_images.
ALTER TABLE user_images
  ADD COLUMN IF NOT EXISTS title VARCHAR(120),
  ADD COLUMN IF NOT EXISTS style VARCHAR(50) NOT NULL DEFAULT 'Casual',
  ADD COLUMN IF NOT EXISTS people INT NOT NULL DEFAULT 2,
  ADD COLUMN IF NOT EXISTS pose_id TEXT,
  ADD COLUMN IF NOT EXISTS pose_title TEXT;
