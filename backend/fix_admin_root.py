"""
Script khôi phục quyền Admin cho tài khoản "root" sau khi nâng cấp tính năng "Quản lý vai trò".
Chạy: python manage.py shell < fix_admin_root.py
(đứng trong thư mục backend, đã activate .venv)

Script này AN TOÀN để chạy nhiều lần (idempotent) — không ảnh hưởng tài khoản/vai trò khác.
"""
import django, os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.contrib.auth.models import Group, User
from ranking.models import Module, RoleModule
from ranking.permissions import ENFORCED_MODULE_CODES

USERNAME = "root"  # đổi lại nếu tên đăng nhập admin của bạn khác "root"

print("=" * 70)
try:
    u = User.objects.get(username=USERNAME)
    print(f"Tìm thấy user '{USERNAME}' (id={u.id})")
except User.DoesNotExist:
    print(f"KHÔNG tìm thấy user '{USERNAME}' — kiểm tra lại đúng tên đăng nhập rồi sửa biến USERNAME ở đầu file.")
    raise SystemExit(1)

print(f"Trước khi sửa: is_superuser={u.is_superuser}, groups={list(u.groups.values_list('name', flat=True))}")

# 1) Đảm bảo root là superuser (bypass toàn bộ, không phụ thuộc Group/RoleModule nào nữa)
if not u.is_superuser or not u.is_staff:
    u.is_superuser = True
    u.is_staff = True
    u.save(update_fields=["is_superuser", "is_staff"])
    print("-> Đã bật is_superuser + is_staff cho root.")
else:
    print("-> root đã là superuser sẵn, không cần đổi.")

# 2) Đảm bảo root cũng nằm trong nhóm "QuanTriVien" (để hiển thị đúng tên vai trò + phòng trường
#    hợp sau này bạn tắt is_superuser đi thì vẫn còn vai trò Admin đầy đủ quyền).
admin_group, _ = Group.objects.get_or_create(name="QuanTriVien")
if not u.groups.filter(id=admin_group.id).exists():
    u.groups.add(admin_group)
    print("-> Đã thêm root vào nhóm 'QuanTriVien'.")
else:
    print("-> root đã ở trong nhóm 'QuanTriVien' sẵn.")

# 3) Đảm bảo nhóm "QuanTriVien" được tích ĐỦ cả 18 phân hệ (phòng trường hợp migration seed
#    0025 không áp dụng đúng trên DB này — ví dụ do Group đã tồn tại từ trước với dữ liệu khác).
existing_codes = set(RoleModule.objects.filter(group=admin_group).values_list("module__code", flat=True))
missing_codes = set(ENFORCED_MODULE_CODES) - existing_codes
if missing_codes:
    modules = Module.objects.filter(code__in=missing_codes)
    found = {m.code for m in modules}
    RoleModule.objects.bulk_create([RoleModule(group=admin_group, module=m) for m in modules])
    print(f"-> Đã bổ sung {len(found)} phân hệ còn thiếu cho 'QuanTriVien': {sorted(found)}")
    still_missing = missing_codes - found
    if still_missing:
        print(f"   CẢNH BÁO: các mã sau không tồn tại trong bảng Module — migration 0025 có thể chưa chạy: {sorted(still_missing)}")
else:
    print("-> Nhóm 'QuanTriVien' đã có đủ 18 phân hệ, không cần bổ sung.")

print("=" * 70)
total_modules_now = RoleModule.objects.filter(group=admin_group).count()
print(f"KẾT QUẢ: root.is_superuser={u.is_superuser} | nhóm QuanTriVien đang có {total_modules_now} phân hệ.")
print("Hãy ĐĂNG XUẤT rồi ĐĂNG NHẬP LẠI tài khoản root trên web (hoặc hard-refresh Ctrl+Shift+R) để lấy quyền mới.")
print("=" * 70)
