"""
Toàn bộ logic nghiệp vụ tính điểm — cùng công thức đã thống nhất với bản demo:
- Elo cho từng trận đấu ĐƠN, hệ số K theo loại trận.
- Trận ĐÔI: chỉ ghi nhận kết quả, không tính Elo (mỗi đội luôn 0 điểm).
- Điểm thưởng một lần theo thành tích chung cuộc của giải.
Tách riêng khỏi views/admin để dễ kiểm thử độc lập (unit test).
"""
import json
import os
import random
import re
import urllib.parse
import urllib.request

from django.utils import timezone
from .models import (
    HandicapRule, KnockoutSlot, Match, MatchMedia, PointHistory, Tournament, TournamentGroup, TournamentPlayerRating,
    TournamentResult, TournamentWaitlist,
)


def verify_recaptcha(token, remote_ip=None):
    """
    Gọi Google reCAPTCHA API để xác minh token do widget phía frontend gửi lên.
    Nếu chưa cấu hình RECAPTCHA_SECRET_KEY (chưa bật tính năng) -> coi như hợp lệ (không chặn oan).
    Nếu gọi Google lỗi (mất mạng, timeout...) -> coi như KHÔNG hợp lệ (an toàn hơn là cho qua).
    """
    secret = os.environ.get("RECAPTCHA_SECRET_KEY", "")
    if not secret:
        return True
    if not token:
        return False
    payload = {"secret": secret, "response": token}
    if remote_ip:
        payload["remoteip"] = remote_ip
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request("https://www.google.com/recaptcha/api/siteverify", data=data)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            result = json.loads(resp.read().decode())
        return bool(result.get("success"))
    except Exception:
        return False

K_FACTOR = {
    Tournament.KHONG_CHAP: 32,
    Tournament.CO_CHAP: 20,
    Match.GIAO_HUU: 10,
}

LOAI_GIAI_LABEL = {
    Tournament.KHONG_CHAP: "Không chấp điểm",
    Tournament.CO_CHAP: "Có chấp điểm",
    Match.GIAO_HUU: "Giao hữu",
}

BONUS_BASE = {"vo_dich": 50, "a_quan": 30, "hang_ba": 20, "tu_ket": 10}
BONUS_LABEL = {"vo_dich": "Vô địch", "a_quan": "Á quân", "hang_ba": "Hạng Ba", "tu_ket": "Tứ kết"}
BONUS_MULT = {Tournament.KHONG_CHAP: 1.6, Tournament.CO_CHAP: 1.0}  # giao hữu: không áp dụng


def _cfg():
    from .models import RankingConfig
    return RankingConfig.get_solo()


def _k_factor_map(cfg):
    return {Tournament.KHONG_CHAP: cfg.k_khong_chap, Tournament.CO_CHAP: cfg.k_co_chap, Match.GIAO_HUU: cfg.k_giao_huu}


def _bonus_base_map(cfg):
    return {"vo_dich": cfg.bonus_vo_dich, "a_quan": cfg.bonus_a_quan, "hang_ba": cfg.bonus_hang_ba, "tu_ket": cfg.bonus_tu_ket}


def _bonus_mult_map(cfg):
    return {Tournament.KHONG_CHAP: cfg.mult_khong_chap, Tournament.CO_CHAP: cfg.mult_co_chap}


def expected_score(r_a, r_b):
    return 1 / (1 + 10 ** ((r_b - r_a) / 400))


def compute_match_delta(r_a, r_b, winner, loai_tran):
    cfg = _cfg()
    k = _k_factor_map(cfg).get(loai_tran, 20)
    e_a = expected_score(r_a, r_b)
    s_a = 1 if winner == "A" else 0
    delta_a = round(k * (s_a - e_a))
    return delta_a, -delta_a


def compute_bonus(placement, loai_giai):
    cfg = _cfg()
    mult = _bonus_mult_map(cfg).get(loai_giai)
    if not mult:
        return 0
    return round(_bonus_base_map(cfg)[placement] * mult)


def _get_or_create_snapshot_rating(tournament, player):
    """Điểm "đóng băng" của `player` khi vào `tournament` — xem TournamentPlayerRating. Tạo mới (lấy
    điểm SỐNG hiện tại của VĐV làm điểm khởi điểm) nếu đây là lần đầu VĐV này có trận đơn trong giải;
    các lần sau trả về đúng con số đã chụp lần đầu, không đổi."""
    snap, _created = TournamentPlayerRating.objects.get_or_create(
        tournament=tournament, player=player, defaults={"rating_start": player.rating},
    )
    return snap.rating_start


def _reason_prefix(tournament, loai, is_doubles):
    tran_word = "đôi" if is_doubles else "đấu"
    if tournament:
        return f"Trận {tran_word} ({LOAI_GIAI_LABEL[loai]}) — {tournament.name}"
    return f"Trận {tran_word} giao hữu"


def record_match(*, tournament, mode="don", player_a, player_b, player_a2=None, player_b2=None,
                  sets_a=None, sets_b=None, date=None, status="completed", stage="", group=None,
                  handicap_a="", handicap_b=""):
    """Tạo 1 trận đấu (đơn hoặc đôi), tự tính điểm, cập nhật rating, ghi lịch sử điểm.
    status="scheduled": trận sắp diễn ra, chưa có tỷ số, không tính điểm — chỉ ghi nhận lịch.

    Trận ĐƠN thuộc 1 giải đấu (tournament khác None): tính delta theo điểm "đóng băng" lúc VĐV vào
    giải (_get_or_create_snapshot_rating), KHÔNG dùng điểm sống — và delta đó CHƯA được áp vào
    Player.rating, chờ "Chốt điểm giải đấu" (xem finalize_tournament). Trận đôi và trận giao hữu
    (không thuộc giải nào) không bị ảnh hưởng — vẫn áp ngay như cũ."""
    if tournament and tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm — vui lòng \"Mở lại giải\" trước khi thêm/sửa trận đấu.")
    loai = tournament.type if tournament else Match.GIAO_HUU
    # Ngày diễn ra: nếu không chỉ định rõ, trận trong giải lấy theo "Từ ngày" của giải đấu (ngày diễn ra
    # giải) — KHÔNG lấy ngày hôm nay (đó là "ngày nhập", đã có sẵn ở Match.created_at, auto_now_add).
    # Trận giao hữu (không thuộc giải nào) vẫn mặc định hôm nay như cũ.
    if date is None:
        date = tournament.date if tournament else timezone.localdate()
    is_doubles = mode == "doi"

    if is_doubles:
        if not player_a2 or not player_b2:
            raise ValueError("Đánh đôi cần đủ 2 VĐV mỗi đội")
        ids = {player_a.id, player_a2.id, player_b.id, player_b2.id}
        if len(ids) != 4:
            raise ValueError("4 VĐV trong trận đôi phải khác nhau")

    if status == "scheduled":
        match = Match.objects.create(
            tournament=tournament, type=loai, mode=mode, status="scheduled", stage=stage, group=group,
            player_a=player_a, player_b=player_b,
            player_a2=player_a2 if is_doubles else None,
            player_b2=player_b2 if is_doubles else None,
            sets_a=None, sets_b=None, winner_side=None,
            delta_a=0, delta_b=0, date=date,
            handicap_a=handicap_a or "", handicap_b=handicap_b or "",
        )
        return match

    if sets_a is None or sets_b is None or sets_a == sets_b:
        raise ValueError("Tỷ số không thể hòa")

    winner_side = "A" if sets_a > sets_b else "B"

    if is_doubles:
        delta_a, delta_b = 0, 0  # đánh đôi: không tính Elo
    elif tournament:
        r_a = _get_or_create_snapshot_rating(tournament, player_a)
        r_b = _get_or_create_snapshot_rating(tournament, player_b)
        delta_a, delta_b = compute_match_delta(r_a, r_b, winner_side, loai)
    else:
        delta_a, delta_b = compute_match_delta(player_a.rating, player_b.rating, winner_side, loai)

    match = Match.objects.create(
        tournament=tournament, type=loai, mode=mode, status="completed", stage=stage, group=group,
        player_a=player_a, player_b=player_b,
        player_a2=player_a2 if is_doubles else None,
        player_b2=player_b2 if is_doubles else None,
        sets_a=sets_a, sets_b=sets_b, winner_side=winner_side,
        delta_a=delta_a, delta_b=delta_b, date=date,
        handicap_a=handicap_a or "", handicap_b=handicap_b or "",
    )

    if tournament and not is_doubles:
        # Giải chưa chốt điểm: delta đã tính sẵn (hiện trong biên bản) nhưng chưa áp vào Player.rating.
        return match
    _apply_and_log(match, is_doubles=is_doubles)
    return match


def _apply_and_log(match, is_doubles):
    """Cộng delta vào rating từng VĐV liên quan + ghi PointHistory cho trận `match`."""
    prefix = _reason_prefix(match.tournament, match.type, is_doubles)
    team_a = [match.player_a, match.player_a2] if is_doubles else [match.player_a]
    team_b = [match.player_b, match.player_b2] if is_doubles else [match.player_b]

    def apply_team(team, other_team, delta, side_won):
        for p in team:
            before = p.rating
            p.rating += delta
            p.save(update_fields=["rating"])
            if is_doubles:
                teammate = [x for x in team if x.id != p.id]
                teammate_name = teammate[0].name if teammate else ""
                opp_names = " & ".join(x.name for x in other_team)
                reason = f"{prefix} cùng {teammate_name} vs {opp_names}"
            else:
                opp_names = other_team[0].name
                reason = f"{prefix} vs {opp_names}"
            PointHistory.objects.create(
                player=p, date=match.date, before=before, after=p.rating, delta=delta,
                reason=reason, match=match,
                match_score=f"{match.sets_a}–{match.sets_b}" if side_won == "A" else f"{match.sets_b}–{match.sets_a}",
                match_result="thắng" if match.winner_side == side_won else "thua",
                is_doubles=is_doubles,
            )

    apply_team(team_a, team_b, match.delta_a, "A")
    apply_team(team_b, team_a, match.delta_b, "B")


def _apply_rating_delta_revert(match):
    """Hoàn tác KHÔNG ĐIỀU KIỆN ảnh hưởng điểm của 1 trận đấu lên tất cả VĐV liên quan (trừ ngược
    delta_a/delta_b đã cộng), xoá lịch sử điểm cũ. Chỉ gọi khi CHẮC CHẮN delta đã từng được áp vào
    Player.rating — xem _revert (có điều kiện) và reopen_tournament (luôn áp dụng)."""
    is_doubles = match.mode == "doi"
    team_a = [match.player_a, match.player_a2] if is_doubles else [match.player_a]
    team_b = [match.player_b, match.player_b2] if is_doubles else [match.player_b]
    for p in team_a:
        p.rating -= match.delta_a
        p.save(update_fields=["rating"])
    for p in team_b:
        p.rating -= match.delta_b
        p.save(update_fields=["rating"])
    match.history_entries.all().delete()


def _revert(match):
    """Hoàn tác ảnh hưởng điểm của 1 trận đấu lên tất cả VĐV liên quan, xoá lịch sử điểm cũ.
    Trận ĐƠN thuộc 1 giải CHƯA chốt điểm: delta chưa từng được áp vào Player.rating (đang "đóng băng"
    chờ chốt điểm — xem record_match/finalize_tournament) nên không có gì để hoàn tác, chỉ cần xoá
    trận là đủ (không được trừ nhầm!). Trận đôi và trận giao hữu/trận đã chốt điểm: hoàn tác như cũ."""
    is_doubles = match.mode == "doi"
    tournament = match.tournament
    applied = is_doubles or not tournament or tournament.rating_finalized
    if not applied:
        return
    _apply_rating_delta_revert(match)


def delete_match(match):
    """Xóa trận đấu, hoàn tác điểm cho toàn bộ VĐV liên quan (cả đơn lẫn đôi) — nếu điểm trận này đã
    từng được áp (xem _revert). Chặn nếu giải đã chốt điểm (phải "Mở lại giải" trước)."""
    if match.tournament and match.tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm — vui lòng \"Mở lại giải\" trước khi xoá trận đấu.")
    _revert(match)
    match.delete()


def delete_player(player):
    """
    Xóa VĐV: hoàn tác điểm cho các VĐV KHÁC từng thi đấu cùng (mỗi trận bị xóa
    sẽ hoàn tác điểm cho cả 2 bên trước khi xóa), xóa toàn bộ trận đấu và
    thành tích giải đấu của VĐV này, rồi mới xóa chính VĐV đó.
    """
    matches = (
        Match.objects.filter(player_a=player)
        | Match.objects.filter(player_b=player)
        | Match.objects.filter(player_a2=player)
        | Match.objects.filter(player_b2=player)
    ).distinct()
    for m in matches:
        _revert(m)  # hoàn tác điểm cho VĐV còn lại (và cả VĐV này, không quan trọng vì sắp xóa)
        m.delete()

    # Hoàn tác điểm thưởng cho ĐỒNG ĐỘI (nếu có — vẫn còn sống, không quan trọng với chính VĐV này vì
    # sắp xóa) trước khi xóa thành tích — KHÔNG xóa thẳng bằng queryset.delete() (sẽ bỏ sót bước hoàn
    # tác điểm, để lại điểm "ma" cho đồng đội).
    for r in TournamentResult.objects.filter(player=player):
        _revert_result_bonus(r)
        r.delete()
    player.delete()


def edit_match(match, *, player_a, player_b, player_a2=None, player_b2=None, sets_a=None, sets_b=None, date=None, handicap_a=None, handicap_b=None):
    """Sửa lại 1 trận đã có: hoàn tác ảnh hưởng cũ (nếu đã tính điểm), tính lại theo thông tin mới.
    Nếu chưa nhập tỷ số (sets_a/sets_b rỗng): trận vẫn ở trạng thái "Sắp diễn ra", không tính điểm.
    Nếu nhập tỷ số (lần đầu hoặc sửa lại): tính điểm và chuyển trạng thái "Đã kết thúc"."""
    tournament = match.tournament
    if tournament and tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm — vui lòng \"Mở lại giải\" trước khi sửa trận đấu.")
    is_doubles = match.mode == "doi"
    if is_doubles and (not player_a2 or not player_b2):
        raise ValueError("Đánh đôi cần đủ 2 VĐV mỗi đội")
    if is_doubles:
        ids = {player_a.id, player_a2.id, player_b.id, player_b2.id}
        if len(ids) != 4:
            raise ValueError("4 VĐV trong trận đôi phải khác nhau")

    entering_score = sets_a is not None and sets_b is not None
    if entering_score and sets_a == sets_b:
        raise ValueError("Tỷ số không thể hòa")

    # Nếu trận trước đó đã tính điểm (Đã kết thúc), hoàn tác trước khi tính lại
    if match.status == "completed":
        _revert(match)
        player_a.refresh_from_db()
        player_b.refresh_from_db()
        if is_doubles:
            player_a2.refresh_from_db()
            player_b2.refresh_from_db()

    match.player_a = player_a
    match.player_b = player_b
    match.player_a2 = player_a2 if is_doubles else None
    match.player_b2 = player_b2 if is_doubles else None
    if date:
        match.date = date
    # handicap_a/b chỉ mang tính ghi chú hiển thị (không ảnh hưởng cách tính điểm — xem compute_match_delta),
    # nên sửa ở đây luôn được phép bất kể trận đã tính điểm hay chưa.
    if handicap_a is not None:
        match.handicap_a = handicap_a
    if handicap_b is not None:
        match.handicap_b = handicap_b

    if not entering_score:
        # Vẫn chưa có tỷ số: giữ ở trạng thái Sắp diễn ra
        match.sets_a = None
        match.sets_b = None
        match.winner_side = None
        match.delta_a = 0
        match.delta_b = 0
        match.status = "scheduled"
        match.save()
        return match

    winner_side = "A" if sets_a > sets_b else "B"
    if is_doubles:
        delta_a, delta_b = 0, 0
    elif tournament:
        r_a = _get_or_create_snapshot_rating(tournament, player_a)
        r_b = _get_or_create_snapshot_rating(tournament, player_b)
        delta_a, delta_b = compute_match_delta(r_a, r_b, winner_side, match.type)
    else:
        delta_a, delta_b = compute_match_delta(player_a.rating, player_b.rating, winner_side, match.type)

    match.sets_a = sets_a
    match.sets_b = sets_b
    match.winner_side = winner_side
    match.delta_a = delta_a
    match.delta_b = delta_b
    match.status = "completed"
    match.save()

    if tournament and not is_doubles:
        return match
    _apply_and_log(match, is_doubles=is_doubles)
    return match


# Lưu ý: phân quyền theo vai trò (role) đã chuyển sang hệ thống "Quản lý vai trò" theo PHÂN HỆ —
# xem ranking/permissions.py (has_module/user_modules/primary_role_name). ROLE_GROUP/GROUP_ROLE/
# get_role() cứng 4 vai trò (admin/manager/scorer/user) trước đây đã được THAY THẾ hoàn toàn và gỡ
# bỏ khỏi đây (không còn nơi nào trong code gọi tới nữa) — vai trò giờ là Django Group tùy ý do
# Admin tự tạo qua "Quản lý vai trò", không còn giới hạn cứng 4 lựa chọn.


def get_linked_player(user):
    """Trả về VĐV đang gắn với tài khoản này, hoặc None nếu chưa gắn/chưa có hồ sơ."""
    from .models import UserProfile
    try:
        return user.profile.player
    except UserProfile.DoesNotExist:
        return None


def set_linked_player(user, player):
    """
    Gắn tài khoản `user` với `player` (hoặc gỡ gắn nếu player=None).
    Mỗi VĐV chỉ được gắn với duy nhất 1 tài khoản — raise ValueError nếu VĐV đã gắn tài khoản khác.
    """
    from .models import UserProfile
    if player is not None:
        conflict = UserProfile.objects.filter(player=player).exclude(user=user).first()
        if conflict:
            raise ValueError(f"VĐV này đã được gắn với tài khoản khác ({conflict.user.username}).")
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.player = player
    profile.save()


def adjust_rating(player, new_rating, reason=None):
    """Admin chỉnh sửa trực tiếp điểm rating của VĐV, có ghi lại lịch sử điểm.
    Đây là nguồn DUY NHẤT (ngoài lúc tạo VĐV) được phép làm thay đổi "điểm gốc" (base_rating) —
    cộng/trừ đúng bằng delta vừa áp dụng cho rating, để base_rating luôn đúng định nghĩa
    "điểm khởi tạo +/- điểm Quản trị viên sửa tay", không bị điểm trận đấu/thưởng ảnh hưởng."""
    new_rating = int(new_rating)
    if new_rating == player.rating:
        return None
    before = player.rating
    delta = new_rating - before
    player.rating = new_rating
    player.base_rating += delta
    player.save(update_fields=["rating", "base_rating"])
    return PointHistory.objects.create(
        player=player, date=timezone.localdate(), before=before, after=new_rating,
        delta=delta, reason=reason or "Quản trị viên chỉnh sửa điểm thủ công",
    )


def _validate_result_group(content_type, player, teammates):
    teammates = list(teammates or [])
    if content_type == "don" and teammates:
        raise ValueError("Nội dung Đơn không có đồng đội.")
    if content_type == "doi" and len(teammates) != 1:
        raise ValueError("Nội dung Đôi cần đúng 1 đồng đội.")
    if content_type == "dong_doi" and len(teammates) < 1:
        raise ValueError("Nội dung Đồng đội cần ít nhất 1 đồng đội.")
    all_ids = [player.id] + [t.id for t in teammates]
    if len(set(all_ids)) != len(all_ids):
        raise ValueError("Danh sách VĐV/đồng đội không được trùng nhau.")
    return teammates


def _apply_result_bonus(result):
    """Cộng thật điểm thưởng của 1 thành tích vào Player.rating + ghi PointHistory chính thức. Chỉ
    gọi khi CHẮC CHẮN chưa áp (xem finalize_tournament) — không tự kiểm tra lại bonus_applied."""
    bonus = result.bonus
    for p in [result.player] + list(result.teammates.all()):
        before = p.rating
        p.rating += bonus
        p.save(update_fields=["rating"])
        PointHistory.objects.create(
            player=p, date=timezone.localdate(), before=before, after=p.rating,
            delta=bonus, reason=f"Thưởng thành tích: {BONUS_LABEL[result.placement]} — {result.tournament.name}",
            result=result,
        )
    result.bonus_applied = True
    result.save(update_fields=["bonus_applied"])


def enter_result(*, tournament, content_type="don", player, teammates=None, placement, apply_bonus=True):
    """Nhập/ghi nhận thành tích chung cuộc của giải (Vô địch/Á quân/Hạng Ba/Tứ kết). KHÔNG cộng điểm
    ngay — "bonus" chỉ là số điểm DỰ KIẾN (tính sẵn theo công thức hiện hành) để hiển thị preview;
    điểm thưởng chỉ thật sự được cộng vào Player.rating 1 LẦN khi Admin bấm "Chốt điểm giải đấu" (xem
    finalize_tournament), CÙNG LÚC với điểm Elo các trận đấu của giải.
    apply_bonus=False: chỉ lưu lại thành tích để ghi nhận (ví dụ bảng vàng), KHÔNG BAO GIỜ cộng điểm,
    kể cả khi giải được chốt điểm."""
    if tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm — vui lòng \"Mở lại giải\" trước khi nhập thành tích.")
    teammates = _validate_result_group(content_type, player, teammates)
    bonus = compute_bonus(placement, tournament.type) if apply_bonus else 0
    result = TournamentResult.objects.create(
        tournament=tournament, content_type=content_type, player=player, placement=placement,
        apply_bonus=apply_bonus, bonus=bonus, bonus_applied=False,
    )
    if teammates:
        result.teammates.set(teammates)
    return result


def _revert_result_bonus(result):
    if result.bonus_applied and result.bonus:
        for p in [result.player] + list(result.teammates.all()):
            p.rating -= result.bonus
            p.save(update_fields=["rating"])
    result.history_entries.all().delete()


def edit_result(result, *, content_type, placement, player, teammates, apply_bonus):
    """Sửa thành tích. Chặn nếu giải đã chốt điểm (phải "Mở lại giải" trước). Giải chưa chốt: thành
    tích luôn ở trạng thái "chưa cộng điểm" (xem enter_result) nên chỉ cần ghi lại thông tin mới +
    tính lại "bonus" dự kiến — không có gì để hoàn tác/áp dụng ngay."""
    if result.tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm — vui lòng \"Mở lại giải\" trước khi sửa thành tích.")
    teammates = _validate_result_group(content_type, player, teammates)

    result.content_type = content_type
    result.placement = placement
    result.player = player
    result.apply_bonus = apply_bonus
    result.bonus = compute_bonus(placement, result.tournament.type) if apply_bonus else 0
    result.bonus_applied = False
    result.save()
    result.teammates.set(teammates)
    return result


def delete_result(result):
    """Xóa 1 thành tích: hoàn tác điểm đã cộng (nếu có — xem _revert_result_bonus) cho VĐV + đồng đội,
    rồi xóa. Chặn nếu giải đã chốt điểm (phải "Mở lại giải" trước)."""
    if result.tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm — vui lòng \"Mở lại giải\" trước khi xoá thành tích.")
    _revert_result_bonus(result)
    result.delete()


def clear_group_matches(group):
    """Xóa TOÀN BỘ trận vòng bảng thuộc 1 bảng đấu (mọi trạng thái, kể cả đã có kết quả), hoàn tác
    điểm Elo cho các trận đã hoàn thành. Dùng khi: (a) "Xếp trận đấu" ghi đè lịch cũ, (b) danh sách
    VĐV trong bảng thay đổi (thêm/gỡ VĐV) làm lịch đã xếp theo vị trí không còn hợp lệ, (c) xóa cả bảng.
    Chặn nếu giải đã chốt điểm (phải "Mở lại giải" trước — xem reopen_tournament)."""
    if group.tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm — vui lòng \"Mở lại giải\" trước khi thay đổi vòng bảng.")
    for m in Match.objects.filter(group=group):
        _revert(m)
        m.delete()


def delete_group(group):
    """Xóa bảng đấu: xóa các trận vòng bảng thuộc bảng này (hoàn tác điểm), rồi xóa bảng."""
    clear_group_matches(group)
    group.delete()


def schedule_group_round_robin(group):
    """"Xếp trận đấu": xóa lịch vòng bảng cũ (nếu có, KỂ CẢ trận đã có kết quả — đã xác nhận với người
    dùng ở phía giao diện trước khi gọi) rồi tạo lại toàn bộ trận "vòng tròn 1 lượt" (đánh đơn) giữa
    các VĐV trong bảng, theo đúng thứ tự "số báo danh" dùng khi in biên bản (print_record.seeded_members
    — Điểm giảm dần, đồng điểm theo Tên A→Z). Mọi trận tạo ra ở trạng thái "Sắp diễn ra" (chưa có tỷ số/
    điểm chấp) — Admin tự nhập kết quả sau, như trận vòng bảng nhập tay bình thường.

    Lưu ý quan trọng: thứ tự "số báo danh" này KHÔNG được lưu lại — nếu sau đó đổi VĐV trong bảng
    (gỡ/thêm), toàn bộ lịch vừa xếp sẽ tự động bị hủy (xem GroupViewSet.partial_update) và Admin phải
    bấm lại "Xếp trận đấu" để xếp lại theo danh sách VĐV mới, đúng vị trí."""
    from . import print_record  # import cục bộ để tránh phụ thuộc vòng (print_record không import services)

    tournament = group.tournament
    if tournament.computed_status == "da_ket_thuc":
        raise ValueError("Giải đấu đã kết thúc, không thể xếp trận đấu.")
    members = print_record.seeded_members(group)
    if len(members) < 2:
        raise ValueError("Bảng cần có ít nhất 2 VĐV để xếp trận đấu.")

    clear_group_matches(group)
    by_seed = {i + 1: p for i, p in enumerate(members)}
    created = []
    for seed_a, seed_b in print_record.round_robin_pairs(len(members)):
        m = record_match(
            tournament=tournament, mode="don", status="scheduled", stage="bang", group=group,
            player_a=by_seed[seed_a], player_b=by_seed[seed_b], date=tournament.date,
        )
        created.append(m)
    return created


def finalize_tournament(tournament):
    """"Chốt điểm giải đấu": áp dụng 1 LẦN DUY NHẤT toàn bộ điểm Elo các trận ĐƠN đã hoàn thành của
    giải (vòng bảng lẫn vòng loại trực tiếp) + điểm thưởng thành tích chung cuộc (Vô địch/Á quân/
    Hạng Ba/Tứ kết) vào Player.rating thật + ghi PointHistory chính thức — GỘP CHUNG 1 hành động.
    Trước khi chốt, delta mỗi trận đã được tính sẵn theo điểm "đóng băng" lúc VĐV vào giải (xem
    record_match/_get_or_create_snapshot_rating) — không phụ thuộc thứ tự áp dụng ở đây, chỉ áp theo
    (date, id) tăng dần cho PointHistory before/after đọc có mạch lạc. Thành tích thì tính lại "bonus"
    MỚI nhất theo cấu hình hiện hành (phòng khi RankingConfig đổi từ lúc nhập tới lúc chốt).

    Bắt buộc phải nhập ÍT NHẤT 1 thành tích (Vô địch/Á quân/...) trước khi chốt — tránh Admin quên
    nhập, vì sau khi chốt phải "Mở lại giải" mới nhập thêm được. Raise nếu giải đã chốt rồi."""
    if tournament.rating_finalized:
        raise ValueError("Giải đấu này đã được chốt điểm rồi.")
    if not TournamentResult.objects.filter(tournament=tournament).exists():
        raise ValueError("Chưa nhập thành tích chung cuộc (Vô địch/Á quân/Hạng Ba/Tứ kết) của giải — vui lòng nhập trước khi chốt điểm.")

    matches = list(
        Match.objects.filter(tournament=tournament, status="completed", mode="don").order_by("date", "id")
    )
    for m in matches:
        _apply_and_log(m, is_doubles=False)

    results = list(
        TournamentResult.objects.filter(tournament=tournament, apply_bonus=True, bonus_applied=False)
        .order_by("created_at", "id")
    )
    for r in results:
        r.bonus = compute_bonus(r.placement, tournament.type)
        r.save(update_fields=["bonus"])
        _apply_result_bonus(r)

    tournament.rating_finalized = True
    tournament.rating_finalized_at = timezone.now()
    tournament.save(update_fields=["rating_finalized", "rating_finalized_at"])
    return {"matches_applied": len(matches), "results_applied": len(results)}


def reopen_tournament(tournament):
    """"Mở lại giải" (hoàn tác chốt điểm): hoàn tác toàn bộ điểm Elo trận đơn LẪN điểm thưởng thành
    tích vừa áp ở lần chốt trước, xoá lịch sử điểm chính thức, đưa giải về trạng thái "đang diễn ra"
    (điểm các VĐV lại "đóng băng" như cũ — không đổi gì tới khi chốt lại) để Admin sửa trận đấu/thành
    tích nếu cần, rồi chốt lại sau. Điểm "khởi điểm" (TournamentPlayerRating) và các dòng thành tích
    (TournamentResult) KHÔNG bị xoá khi mở lại — chỉ "bonus_applied" được đưa về False để chốt lại
    sau tính lại từ đầu. Raise nếu giải chưa từng chốt điểm."""
    if not tournament.rating_finalized:
        raise ValueError("Giải đấu này chưa được chốt điểm.")
    matches = Match.objects.filter(tournament=tournament, status="completed", mode="don")
    for m in matches:
        _apply_rating_delta_revert(m)

    results = TournamentResult.objects.filter(tournament=tournament, bonus_applied=True)
    for r in results:
        _revert_result_bonus(r)
        r.bonus_applied = False
        r.save(update_fields=["bonus_applied"])

    tournament.rating_finalized = False
    tournament.rating_finalized_at = None
    tournament.save(update_fields=["rating_finalized", "rating_finalized_at"])


def delete_tournament(tournament):
    """
    Xóa giải đấu: xóa toàn bộ trận đấu của giải (hoàn tác điểm cho VĐV liên quan),
    xóa toàn bộ thành tích/điểm thưởng của giải (hoàn tác điểm cho VĐV nhận thưởng),
    rồi mới xóa chính giải đấu đó. (KnockoutSlot tự xóa theo vì on_delete=CASCADE trên tournament;
    Match của các ô đã bị xóa sạch ở vòng lặp trên nên không còn gì để hoàn tác thêm.)
    """
    for m in Match.objects.filter(tournament=tournament):
        _revert(m)
        m.delete()

    # Gọi thẳng _revert_result_bonus (không qua delete_result) — delete_result CHẶN khi giải đã chốt
    # điểm (bắt "Mở lại giải" trước), nhưng xóa CẢ giải đấu thì không cần/không nên bị chặn như vậy,
    # giống cách Match ở trên cũng gọi thẳng _revert thay vì delete_match.
    for r in TournamentResult.objects.filter(tournament=tournament):
        _revert_result_bonus(r)
        r.delete()

    tournament.delete()


# ================= Sơ đồ vòng loại trực tiếp (KnockoutSlot) =================

KNOCKOUT_ALLOWED_SIZES = [2, 4, 8, 16, 32]
KNOCKOUT_DEFAULT_STAGE_NAMES = {
    1: "Chung kết", 2: "Bán kết", 4: "Tứ kết", 8: "Vòng 1/8", 16: "Vòng 1/16", 32: "Vòng 1/32",
}


def generate_bracket(tournament, first_round_matches):
    """Sinh toàn bộ "khung" sơ đồ (các ô trống, từ vòng đầu tới Chung kết) cho 1 giải đấu.
    `first_round_matches` = số trận ở vòng đầu tiên (2/4/8/16/32) — vòng sau luôn bằng nửa vòng
    trước, cho tới khi còn 1 ô = Chung kết. Chỉ tạo được khi giải CHƯA có sơ đồ nào."""
    if first_round_matches not in KNOCKOUT_ALLOWED_SIZES:
        raise ValueError("Số trận vòng đầu không hợp lệ (chỉ chọn 2, 4, 8, 16 hoặc 32).")
    if KnockoutSlot.objects.filter(tournament=tournament).exists():
        raise ValueError("Giải đấu này đã có sơ đồ — hãy xóa sơ đồ cũ trước khi tạo lại.")

    size = first_round_matches
    round_no = 1
    slots = []
    while size >= 1:
        name = KNOCKOUT_DEFAULT_STAGE_NAMES.get(size, f"Vòng {size} trận")
        for i in range(size):
            slots.append(KnockoutSlot(tournament=tournament, round_no=round_no, slot_index=i, stage_name=name))
        size //= 2
        round_no += 1
    KnockoutSlot.objects.bulk_create(slots)
    return list(KnockoutSlot.objects.filter(tournament=tournament).order_by("round_no", "slot_index"))


def delete_bracket(tournament):
    """Xóa toàn bộ sơ đồ của giải — xóa luôn mọi trận đã nhập trong sơ đồ (hoàn tác điểm Elo)."""
    for slot in KnockoutSlot.objects.filter(tournament=tournament, match__isnull=False):
        delete_match(slot.match)
    KnockoutSlot.objects.filter(tournament=tournament).delete()


def rename_knockout_round(tournament, round_no, new_name):
    """Đổi tên 1 vòng đấu (áp dụng cho mọi ô trong vòng đó + đồng bộ sang Match.stage của các
    trận đã nhập thuộc vòng đó, để các chỗ hiển thị khác trong app vẫn đúng tên)."""
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("Tên vòng không được để trống.")
    slots = KnockoutSlot.objects.filter(tournament=tournament, round_no=round_no)
    if not slots.exists():
        raise ValueError("Không tìm thấy vòng đấu này.")
    slots.update(stage_name=new_name)
    Match.objects.filter(knockout_slot__in=slots).update(stage=new_name)
    return list(slots)


def ensure_slot_editable(slot):
    """Chặn sửa/xóa 1 ô nếu ô kế tiếp (vòng sau) ĐÃ có trận HOÀN TẤT (đã tính điểm Elo) dựa trên
    người thắng của ô này — an toàn hơn: phải xóa trận vòng sau đó trước thì mới sửa được ô này."""
    nxt = slot.next_slot()
    if nxt and nxt.match_id and nxt.match.status == "completed":
        raise ValueError(
            f"Không thể sửa — vòng sau (\"{nxt.stage_name}\") đã có trận hoàn tất dựa trên kết quả ô này. "
            "Hãy xóa trận đó trước rồi mới sửa lại ô này."
        )


def set_slot_bye(slot, *, mode, player, player2=None):
    """Đánh dấu 1 ô là MIỄN ĐẤU (BYE): chỉ 1 VĐV (hoặc 1 cặp, nếu đánh đôi) — coi như thắng ngay,
    không tính Elo. Nếu ô đang có trận/BYE cũ, xóa/hoàn tác trước khi gán lại."""
    ensure_slot_editable(slot)
    if mode == "doi" and not player2:
        raise ValueError("Ô đánh đôi cần chọn đủ 2 VĐV cho bên miễn đấu.")
    if mode == "don" and player2:
        raise ValueError("Ô đánh đơn chỉ chọn 1 VĐV miễn đấu.")
    if slot.match_id:
        delete_match(slot.match)
    slot.match = None
    slot.mode = mode
    slot.bye_player = player
    slot.bye_player2 = player2 if mode == "doi" else None
    slot.save(update_fields=["match", "mode", "bye_player", "bye_player2"])
    return slot


def set_slot_match(slot, *, mode, player_a, player_b, player_a2=None, player_b2=None,
                    sets_a=None, sets_b=None, status="completed", handicap_a="", handicap_b="", date=None):
    """Xếp 1 trận đấu thật vào ô (ghi đè trận/BYE cũ nếu có, hoàn tác điểm của dữ liệu cũ trước)."""
    ensure_slot_editable(slot)
    if slot.match_id:
        delete_match(slot.match)
    match = record_match(
        tournament=slot.tournament, mode=mode, player_a=player_a, player_b=player_b,
        player_a2=player_a2, player_b2=player_b2, sets_a=sets_a, sets_b=sets_b,
        date=date, status=status, stage=slot.stage_name, group=None,
        handicap_a=handicap_a, handicap_b=handicap_b,
    )
    slot.mode = mode
    slot.match = match
    slot.bye_player = None
    slot.bye_player2 = None
    slot.save(update_fields=["mode", "match", "bye_player", "bye_player2"])
    return slot


def clear_slot(slot):
    """Bỏ trống lại 1 ô: xóa BYE hoặc xóa trận gắn với ô (hoàn tác điểm nếu trận đã hoàn tất)."""
    ensure_slot_editable(slot)
    if slot.match_id:
        delete_match(slot.match)
    slot.match = None
    slot.bye_player = None
    slot.bye_player2 = None
    slot.save(update_fields=["match", "bye_player", "bye_player2"])
    return slot


# ================= Thư viện ảnh / video YouTube cho từng trận đấu (MatchMedia) =================
# Thuần companion table — không đụng tới Match/Elo. Xóa media không hoàn tác điểm gì cả.

MATCH_MEDIA_MAX_PHOTOS = 5
MATCH_MEDIA_MAX_YOUTUBE = 1

YOUTUBE_ID_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)


def extract_youtube_id(url):
    m = YOUTUBE_ID_RE.search(url or "")
    if not m:
        raise ValueError("Link YouTube không hợp lệ — hãy dán link dạng youtube.com/watch?v=... hoặc youtu.be/...")
    return m.group(1)


def add_match_photo(match, *, image, caption="", user=None):
    count = match.media_items.filter(media_type=MatchMedia.PHOTO).count()
    if count >= MATCH_MEDIA_MAX_PHOTOS:
        raise ValueError(f"Trận đấu này đã có tối đa {MATCH_MEDIA_MAX_PHOTOS} ảnh — hãy xóa bớt ảnh cũ trước khi thêm.")
    order = match.media_items.count()
    media = MatchMedia(
        match=match, media_type=MatchMedia.PHOTO, image=image,
        caption=(caption or "").strip(), order=order, uploaded_by=user if user and user.is_authenticated else None,
    )
    media.full_clean(exclude=["youtube_url", "youtube_video_id"])
    media.save()
    return media


def add_match_youtube(match, *, youtube_url, caption="", user=None):
    count = match.media_items.filter(media_type=MatchMedia.YOUTUBE).count()
    if count >= MATCH_MEDIA_MAX_YOUTUBE:
        raise ValueError(f"Trận đấu này đã có tối đa {MATCH_MEDIA_MAX_YOUTUBE} video YouTube — hãy xóa video cũ trước khi thêm.")
    video_id = extract_youtube_id(youtube_url)
    order = match.media_items.count()
    media = MatchMedia.objects.create(
        match=match, media_type=MatchMedia.YOUTUBE, youtube_url=youtube_url.strip(), youtube_video_id=video_id,
        caption=(caption or "").strip(), order=order, uploaded_by=user if user and user.is_authenticated else None,
    )
    return media


def delete_match_media(media):
    media.delete()


# ================= Quy tắc điểm chấp (HandicapRule) =================
# Tab "Điểm chấp" trong trang Quản lý điểm (chỉ Admin). Thuần dữ liệu cấu hình, không ảnh hưởng
# cách tính điểm — chỉ dùng để ĐỀ XUẤT điểm chấp ở giao diện nhập trận khi giải/giao hữu "Có chấp điểm".

def _ranges_overlap(min_a, max_a, min_b, max_b):
    """So 2 khoảng [min, max] (max=None nghĩa là +∞) có giao nhau không."""
    hi_a = max_a if max_a is not None else float("inf")
    hi_b = max_b if max_b is not None else float("inf")
    return min_a <= hi_b and min_b <= hi_a


def validate_handicap_rule_range(min_diff, max_diff, exclude_id=None):
    if max_diff is not None and max_diff < min_diff:
        raise ValueError("Giá trị \"Đến\" phải lớn hơn hoặc bằng \"Từ\".")
    qs = HandicapRule.objects.all()
    if exclude_id is not None:
        qs = qs.exclude(id=exclude_id)
    for rule in qs:
        if _ranges_overlap(min_diff, max_diff, rule.min_diff, rule.max_diff):
            rng = f"{rule.min_diff}–{rule.max_diff}" if rule.max_diff is not None else f"{rule.min_diff} trở lên"
            raise ValueError(f"Khoảng này chồng lấn với quy tắc đã có ({rng}) — hãy chỉnh lại cho không trùng nhau.")


def create_handicap_rule(*, min_diff, max_diff, handicap_text):
    validate_handicap_rule_range(min_diff, max_diff)
    return HandicapRule.objects.create(min_diff=min_diff, max_diff=max_diff, handicap_text=handicap_text or "")


def update_handicap_rule(rule, *, min_diff, max_diff, handicap_text):
    validate_handicap_rule_range(min_diff, max_diff, exclude_id=rule.id)
    rule.min_diff = min_diff
    rule.max_diff = max_diff
    rule.handicap_text = handicap_text or ""
    rule.save(update_fields=["min_diff", "max_diff", "handicap_text"])
    return rule


def delete_handicap_rule(rule):
    rule.delete()


# ================= Bốc thăm chia bảng (chỉ Quản trị viên — xem views.TournamentViewSet) =================

def draw_groups(tournament, *, max_per_group=None, use_seeds=True, teams=None):
    """Bốc thăm chia bảng NGẪU NHIÊN cho các VĐV "Đã xác nhận" trong Danh sách chờ của giải, rải vào
    TẤT CẢ các Bảng đấu đã tạo sẵn (Admin phải tạo bảng trước — không tự tạo bảng ở đây).

    Ràng buộc áp dụng TRƯỚC, nhưng việc chọn CỤ THỂ bảng nào cho từng VĐV vẫn random thật sự trong
    phạm vi các bảng còn hợp lệ (yêu cầu #6 — ngẫu nhiên sau khi đã áp ràng buộc):
    - Hạt giống (`TournamentWaitlist.seed_group`): VĐV CÙNG 1 nhóm hạt giống không được chung bảng
      với nhau. Xử lý ưu tiên nhóm 1 trước, nhóm 2 sau... (nhóm KHÁC NHAU được phép chung bảng).
    - `teams`: list các nhóm VĐV "chung đội" (vd [[id1,id2],[id5,id6,id7]]) — VĐV CÙNG 1 nhóm trong
      đây không được chung bảng với nhau. Không lưu lại — chỉ dùng 1 lần ngay trong lần bốc này.
    - `max_per_group`: giới hạn số VĐV tối đa/bảng (None = không giới hạn). Nếu số VĐV không chia
      hết, các bảng sẽ lệch nhau tối đa 1 người (thuật toán luôn ưu tiên rải vào bảng đang ít người
      nhất trong số các bảng còn hợp lệ).

    Tiền điều kiện: TẤT CẢ bảng đấu của giải phải đang RỖNG — tránh trộn VĐV xếp thủ công từ trước
    với VĐV do bốc thăm (gây khó xác định phạm vi khi cần "Xóa bốc thăm" sau này).

    Trả về list [{"player_id":, "group_id":}, …] THEO ĐÚNG THỨ TỰ nên phát hiệu ứng "live" ở FE (thứ
    tự này chính là thứ tự thuật toán xếp: hạt giống nhóm 1 → nhóm 2 → … → VĐV còn lại, mỗi nhóm đã
    được xáo ngẫu nhiên trước khi rải)."""
    groups = list(TournamentGroup.objects.filter(tournament=tournament).order_by("name"))
    if len(groups) < 2:
        raise ValueError("Giải đấu cần có ít nhất 2 Bảng đấu (đã tạo sẵn) trước khi bốc thăm.")
    if any(g.players.exists() for g in groups):
        raise ValueError(
            "Các bảng đấu hiện đã có VĐV — hãy dùng \"Xóa bốc thăm\" (hoặc tự xóa thủ công) trước khi bốc lại."
        )

    entries = list(
        TournamentWaitlist.objects.filter(tournament=tournament, status=TournamentWaitlist.XAC_NHAN)
        .select_related("player")
    )
    if not entries:
        raise ValueError("Danh sách chờ chưa có VĐV nào ở trạng thái \"Đã xác nhận\".")

    n_groups = len(groups)
    n_players = len(entries)
    if max_per_group is not None and n_players > max_per_group * n_groups:
        raise ValueError(
            f"Có {n_players} VĐV nhưng giới hạn tối đa {max_per_group}/bảng × {n_groups} bảng chỉ "
            f"chứa được tối đa {max_per_group * n_groups} VĐV — hãy tăng giới hạn hoặc thêm bảng."
        )

    valid_ids = {e.player_id for e in entries}
    seed_tiers = {}
    unseeded_ids = []
    for e in entries:
        if use_seeds and e.seed_group:
            seed_tiers.setdefault(e.seed_group, []).append(e.player_id)
        else:
            unseeded_ids.append(e.player_id)

    for tier, pids in seed_tiers.items():
        if len(pids) > n_groups:
            raise ValueError(
                f"Hạt giống nhóm {tier} có {len(pids)} VĐV nhưng chỉ có {n_groups} bảng — không thể "
                f"đảm bảo không trùng bảng cho nhóm này. Hãy giảm hạt giống nhóm {tier} hoặc thêm bảng."
            )

    # teams: bỏ id không hợp lệ (không nằm trong danh sách chờ "Đã xác nhận"), bỏ trùng, bỏ nhóm <2 người.
    cleaned_teams = []
    for team in (teams or []):
        ids = [pid for pid in dict.fromkeys(team) if pid in valid_ids]
        if len(ids) >= 2:
            cleaned_teams.append(ids)
    for i, team in enumerate(cleaned_teams):
        if len(team) > n_groups:
            raise ValueError(
                f"Một nhóm \"chung đội\" có {len(team)} VĐV nhưng chỉ có {n_groups} bảng — không thể "
                f"tách hết ra bảng khác nhau. Hãy thêm bảng hoặc giảm bớt VĐV trong nhóm này."
            )
    team_of = {}
    for i, team in enumerate(cleaned_teams):
        for pid in team:
            team_of[pid] = i

    def run_attempt():
        counts = {g.id: 0 for g in groups}
        used_seeds = {g.id: set() for g in groups}
        used_teams = {g.id: set() for g in groups}
        order = []

        def place(pid, seed_tier):
            team_idx = team_of.get(pid)
            candidates = [
                g for g in groups
                if counts[g.id] < (max_per_group if max_per_group is not None else n_players)
                and (seed_tier is None or seed_tier not in used_seeds[g.id])
                and (team_idx is None or team_idx not in used_teams[g.id])
            ]
            if not candidates:
                return False
            min_count = min(counts[g.id] for g in candidates)
            pool = [g for g in candidates if counts[g.id] == min_count]
            g = random.choice(pool)
            counts[g.id] += 1
            if seed_tier is not None:
                used_seeds[g.id].add(seed_tier)
            if team_idx is not None:
                used_teams[g.id].add(team_idx)
            order.append((pid, g.id))
            return True

        for tier in sorted(seed_tiers.keys()):
            pids = seed_tiers[tier][:]
            random.shuffle(pids)
            for pid in pids:
                if not place(pid, tier):
                    return None
        rest = unseeded_ids[:]
        random.shuffle(rest)
        rest.sort(key=lambda pid: 0 if pid in team_of else 1)  # VĐV "chung đội" rải trước cho dễ xếp
        for pid in rest:
            if not place(pid, None):
                return None
        return order

    order = None
    for _ in range(200):
        order = run_attempt()
        if order is not None:
            break
    if order is None:
        raise ValueError(
            "Không tìm được cách chia bảng thỏa mãn các ràng buộc hạt giống/chung đội/giới hạn hiện "
            "tại — hãy thử nới lỏng bớt (tăng số bảng, tăng giới hạn tối đa/bảng, hoặc giảm ràng buộc)."
        )

    for pid, gid in order:
        TournamentGroup.objects.get(id=gid).players.add(pid)

    return [{"player_id": pid, "group_id": gid} for pid, gid in order]


def undo_draw(tournament):
    """Xóa kết quả bốc thăm: xóa sạch VĐV khỏi TẤT CẢ bảng đấu của giải (KHÔNG xóa chính các bảng),
    quay về trạng thái "bảng rỗng" ban đầu. Chặn hoàn toàn nếu giải đã có bất kỳ trận vòng bảng nào
    được nhập (Match.group không rỗng) — để tránh trận đấu "mồ côi" không khớp với danh sách VĐV của
    bảng (cùng tinh thần nguyên tắc bảo toàn dữ liệu áp dụng cho mọi thao tác xóa/sửa trong hệ
    thống)."""
    if Match.objects.filter(tournament=tournament, group__isnull=False).exists():
        raise ValueError(
            "Giải đấu này đã có trận đấu được nhập trong bảng — không thể xóa bốc thăm. Hãy xóa các "
            "trận đó (hoặc xóa cả bảng) trước nếu muốn bốc thăm lại."
        )
    for g in TournamentGroup.objects.filter(tournament=tournament):
        g.players.clear()
