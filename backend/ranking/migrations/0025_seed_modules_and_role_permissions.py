"""
Khởi tạo danh mục Module (cây phân hệ) + tích sẵn quyền cho 4 vai trò (Group) đã tồn tại từ trước,
đúng khớp hành vi hiện tại của hệ thống (đã rà soát + thống nhất với người dùng trước khi thêm tính
năng "Quản lý vai trò") — để KHÔNG tài khoản nào bị đổi quyền khi triển khai migration này.

reverse: xóa sạch Module/RoleModule vừa tạo (RoleModule tự xóa theo CASCADE khi xóa Module).
"""
from django.db import migrations

# Sao chép nguyên văn từ ranking/permissions.py tại thời điểm viết migration này — KHÔNG import trực
# tiếp từ app code trong migration (quy ước chuẩn của Django: migration phải tự chứa dữ liệu, không
# phụ thuộc vào code có thể đổi khác về sau).
MODULE_CATALOG = [
    ("players", "Quản lý VĐV (thêm/sửa/xóa)", None, 10),

    ("tournaments", "Giải đấu", None, 20),
    ("tournaments.manage", "Tạo / sửa thông tin giải đấu", "tournaments", 21),
    ("tournaments.delete", "Xóa giải đấu", "tournaments", 22),
    ("matches.add", "Nhập trận đấu", "tournaments", 23),
    ("matches.manage", "Sửa / xóa trận đấu đã nhập", "tournaments", 24),
    ("groups.manage", "Quản lý bảng đấu (vòng bảng)", "tournaments", 25),
    ("bracket.create", "Tạo sơ đồ vòng loại trực tiếp", "tournaments", 26),
    ("bracket.manage", "Xóa sơ đồ / đổi tên vòng đấu", "tournaments", 27),
    ("draw.manage", "Bốc thăm chia bảng", "tournaments", 28),
    ("results.manage", "Nhập / sửa / xóa thành tích chung cuộc", "tournaments", 29),
    ("rating.finalize", "Chốt điểm / Mở lại giải", "tournaments", 30),
    ("waitlist.manage", "Danh sách chờ: duyệt / sửa / xóa", "tournaments", 31),
    ("media.add", "Ảnh/video trận đấu — thêm", "tournaments", 32),
    ("media.delete", "Ảnh/video trận đấu — xóa", "tournaments", 33),

    ("users", "Quản lý User", None, 40),
    ("roles.manage", "Quản lý vai trò", "users", 41),

    ("ranking_config", "Cấu hình điểm & quy tắc chấp điểm", None, 50),
    ("site_visits", "Thống kê truy cập", None, 60),
]
ENFORCED_MODULE_CODES = [c for c, _, _, _ in MODULE_CATALOG if c != "tournaments"]
DEFAULT_ROLE_MODULES = {
    "QuanTriVien": list(ENFORCED_MODULE_CODES),
    "QuanLyGiaiDau": [
        "tournaments.manage", "matches.add", "groups.manage", "bracket.create",
        "results.manage", "waitlist.manage", "media.add",
    ],
    "NguoiNhapLieu": ["matches.add", "media.add"],
    "NguoiDung": [],
}


def seed(apps, schema_editor):
    Module = apps.get_model("ranking", "Module")
    Group = apps.get_model("auth", "Group")
    RoleModule = apps.get_model("ranking", "RoleModule")

    by_code = {}
    # Tạo 2 lượt: lượt 1 tạo hết các Module (parent=None tạm), lượt 2 gán parent — tránh phụ thuộc
    # thứ tự khai báo trong MODULE_CATALOG (ví dụ con khai báo trước cha).
    for code, label, _parent_code, order in MODULE_CATALOG:
        obj, _ = Module.objects.get_or_create(code=code, defaults={"label": label, "order": order})
        if obj.label != label or obj.order != order:
            obj.label, obj.order = label, order
            obj.save(update_fields=["label", "order"])
        by_code[code] = obj
    for code, _label, parent_code, _order in MODULE_CATALOG:
        parent = by_code[parent_code] if parent_code else None
        obj = by_code[code]
        if obj.parent_id != (parent.id if parent else None):
            obj.parent = parent
            obj.save(update_fields=["parent"])

    # 4 Group này đã được tạo sẵn từ trước (lệnh quản lý setup_groups / đăng ký tài khoản) — chỉ
    # get_or_create để migration chạy an toàn trên mọi môi trường (kể cả DB test trống trơn).
    for group_name, codes in DEFAULT_ROLE_MODULES.items():
        group, _ = Group.objects.get_or_create(name=group_name)
        for code in codes:
            RoleModule.objects.get_or_create(group=group, module=by_code[code])


def unseed(apps, schema_editor):
    Module = apps.get_model("ranking", "Module")
    codes = [c for c, _, _, _ in MODULE_CATALOG]
    Module.objects.filter(code__in=codes).delete()  # RoleModule tự xóa theo (CASCADE)


class Migration(migrations.Migration):

    dependencies = [
        ("ranking", "0024_module_rolemodule"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
