"""
"Quản lý vai trò": danh mục CỐ ĐỊNH các phân hệ (Module) mà code định nghĩa sẵn, hàm tra cứu quyền
`has_module()` (thay cho so sánh role-string cứng kiểu `role == "admin"` trước đây), và các
permission class dùng chung cho views.py — viết theo PHÂN HỆ thay vì theo VAI TRÒ, để Admin có thể
tự tạo vai trò mới / tùy chỉnh quyền qua giao diện mà không cần sửa code.

Vai trò = Django Group như trước giờ (không đổi cách gán User↔Group, không có rủi ro với tài khoản
đã tồn tại) — chỉ "quyền của vai trò đó gồm những gì" là chuyển từ cố định trong code sang tra bảng
RoleModule trong DB.

Tài khoản `is_superuser=True` LUÔN được coi là có đủ mọi phân hệ — bất kể vai trò/tích gì — để không
ai lỡ tự khóa hết quyền quản trị của chính mình qua màn "Quản lý vai trò".
"""
from rest_framework import permissions

# (code, label, parent_code, order). `parent_code=None` + không bao giờ được `has_module()` kiểm tra
# tới (vd "tournaments") = THUẦN NHÓM HIỂN THỊ trên cây — tích ô này ở giao diện chỉ để tích/bỏ tích
# hàng loạt các phân hệ con, bản thân không cấp quyền gì (xem Module.__doc__ trong models.py).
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

# Danh sách phân hệ thật sự được enforce (loại "tournaments" — nhóm hiển thị thuần tuý).
ENFORCED_MODULE_CODES = [c for c, _, _, _ in MODULE_CATALOG if c != "tournaments"]

# Quyền mặc định của 4 vai trò (Group) đã tồn tại từ trước — PHẢI khớp đúng hành vi hiện tại của hệ
# thống (đã rà soát + thống nhất với người dùng trước khi thêm tính năng "Quản lý vai trò"), dùng
# trong migration dữ liệu để KHÔNG tài khoản nào bị đổi quyền khi triển khai tính năng mới này.
DEFAULT_ROLE_MODULES = {
    "QuanTriVien": list(ENFORCED_MODULE_CODES),  # Quản trị viên: full toàn bộ 18 phân hệ
    "QuanLyGiaiDau": [
        "tournaments.manage", "matches.add", "groups.manage", "bracket.create",
        "results.manage", "waitlist.manage", "media.add",
    ],
    "NguoiNhapLieu": ["matches.add", "media.add"],
    "NguoiDung": [],
}


def has_module(user, code):
    """User có phân hệ `code` hay không — qua is_superuser (bypass toàn bộ) hoặc qua Group đang
    tham gia có RoleModule gắn phân hệ này."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    from .models import RoleModule  # import cục bộ tránh phụ thuộc vòng lúc Django nạp app
    group_ids = user.groups.values_list("id", flat=True)
    return RoleModule.objects.filter(group_id__in=group_ids, module__code=code).exists()


def has_any_module(user, codes):
    return any(has_module(user, c) for c in codes)


def user_modules(user):
    """Toàn bộ mã phân hệ (leaf) mà `user` đang có — dùng trả về ở /auth/login/ và /auth/me/ để
    frontend tự dựng các cờ quyền (thay cho so sánh `role === "admin"` cứng trước đây)."""
    if not user or not getattr(user, "is_authenticated", False):
        return []
    if user.is_superuser:
        return list(ENFORCED_MODULE_CODES)
    from .models import RoleModule  # import cục bộ tránh phụ thuộc vòng
    group_ids = user.groups.values_list("id", flat=True)
    codes = RoleModule.objects.filter(group_id__in=group_ids).values_list("module__code", flat=True).distinct()
    return sorted(codes)


def primary_role_name(user):
    """Tên vai trò (Group.name) đầu tiên của user — chỉ để HIỂN THỊ (vd góc trên bên phải), KHÔNG
    dùng để enforce quyền (xem has_module/user_modules). None nếu không thuộc Group nào."""
    if not user or not getattr(user, "is_authenticated", False):
        return None
    g = user.groups.first()
    if g:
        return g.name
    return "Quản trị viên (superuser)" if user.is_superuser else None


def module_permission(*codes):
    """Permission class: GET/HEAD/OPTIONS luôn công khai (ai cũng xem được — giữ nguyên hành vi hiện
    tại, "Quản lý vai trò" chỉ giới hạn phần Thêm/Sửa/Xóa); các method khác yêu cầu có ÍT NHẤT 1
    trong các phân hệ `codes`."""

    class _Perm(permissions.BasePermission):
        def has_permission(self, request, view):
            if request.method in permissions.SAFE_METHODS:
                return True
            return has_any_module(request.user, codes)

    return _Perm


def module_permission_strict(*codes):
    """Giống `module_permission` nhưng áp dụng cho CẢ GET — dùng cho các phân hệ KHÔNG công khai
    (Quản lý User/Vai trò, Cấu hình điểm, Thống kê truy cập)."""

    class _Perm(permissions.BasePermission):
        def has_permission(self, request, view):
            return has_any_module(request.user, codes)

    return _Perm
