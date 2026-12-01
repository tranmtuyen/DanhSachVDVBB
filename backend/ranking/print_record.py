# -*- coding: utf-8 -*-
"""Sinh "Biên bản thi đấu" (PDF/DOCX) cho 1 bảng đấu vòng tròn — xem GroupViewSet.print_record.

Thiết kế theo đúng mẫu biên bản giấy CLB đang dùng (xem trao đổi với người dùng):
  - Bảng 1 (STT/Tên VĐV/Điểm): xếp hạt giống theo Điểm (rating) hiện tại, giảm dần — đồng điểm xếp
    theo tên A→Z. Thứ tự này = "số báo danh" (seed) dùng xuyên suốt biên bản.
  - Bảng 2 (bảng chéo): ô [hàng i, cột j] hiển thị tỷ số ván của i khi đã có trận hoàn thành giữa
    i và j (từ góc nhìn của i) — còn lại để trống (ghi tay trong lúc thi đấu). Thắng/Thua/Tỷ số/Hạng
    tính tạm theo kết quả đã có (có thể chưa đầy đủ nếu giải chưa đấu xong).
  - Bảng 3 (lịch thi đấu): sinh theo thuật toán vòng tròn chuẩn (circle method) từ danh sách hạt
    giống — ĐỘC LẬP với các trận đã có trong CSDL (biên bản thường in RA TRƯỚC khi nhập trận). Giờ
    đấu tự tính từ "Giờ bắt đầu" + "Cách nhau bao nhiêu phút" (chỉ hiển thị trên bản in, không lưu).
    Điểm chấp tra theo đúng bảng Quy tắc điểm chấp (HandicapRule) đang cấu hình, CHỈ áp dụng khi
    giải là "Có chấp điểm"; 2 VĐV bằng điểm tuyệt đối hiển thị "-" (không chấp). Cột "Ván 1..5" LUÔN
    để trống (hệ thống không lưu điểm từng ván) — chỉ cột "Kết quả" được điền sẵn nếu trận đó đã có
    kết quả hoàn thành (chế độ đơn) trong CSDL, khớp đúng 2 VĐV của cặp đấu.
"""
import io
import os

from .models import HandicapRule, Match

FONT_DIR = os.path.join(os.path.dirname(__file__), "fonts")
FONT_REGULAR_PATH = os.path.join(FONT_DIR, "DejaVuSans.ttf")
FONT_BOLD_PATH = os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf")

WEEKDAY_VN = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"]


def vn_date_text(d):
    if not d:
        return ""
    return f"({WEEKDAY_VN[d.weekday()]} ngày {d.day} tháng {d.month} năm {d.year})"


def _reduce_back_to_back(order):
    """Sửa cục bộ (local repair): bảng chéo thi đấu TUẦN TỰ trên 1 bàn (không có khái niệm nhiều sân
    đấu song song), nên thứ tự "vòng" chuẩn (circle method) có thể vô tình xếp 1 VĐV đánh 2 trận liên
    tiếp không có thời gian nghỉ, ngay tại ranh giới giữa 2 vòng. Hàm này quét và hoán đổi vị trí 2
    trận (không đổi cặp đấu, chỉ đổi THỨ TỰ) mỗi khi tìm được cách hoán đổi làm giảm số lần liên tiếp
    đó mà không gây thêm lỗi mới ở chỗ khác — lặp tới khi không còn cải thiện được nữa. Đã kiểm chứng
    bằng brute-force: với bảng rất ít VĐV (3–4 người) việc có 1 VĐV phải đánh 2 trận liên tiếp là
    KHÔNG THỂ TRÁNH KHỎI về mặt toán học (không đủ VĐV để xen kẽ) — hàm chỉ sửa được khi thực sự có
    cách sắp xếp tốt hơn."""
    order = list(order)
    total = len(order)
    for _ in range(20):  # tối đa 20 lượt quét — dư sức hội tụ với số VĐV thực tế của 1 bảng đấu
        improved = False
        for i in range(total - 1):
            a, b = order[i]
            x, y = order[i + 1]
            if not ({a, b} & {x, y}):
                continue
            for j in range(i + 2, total):
                cand = order[j]
                if {a, b} & set(cand):
                    continue
                swapped = order[:]
                swapped[i + 1], swapped[j] = swapped[j], swapped[i + 1]
                ok = True
                if j - 1 >= 0 and set(swapped[j - 1]) & set(swapped[j]):
                    ok = False
                if ok and j + 1 < total and set(swapped[j]) & set(swapped[j + 1]):
                    ok = False
                if ok:
                    order = swapped
                    improved = True
                    break
        if not improved:
            break
    return order


def round_robin_pairs(n):
    """Sinh lịch vòng tròn chuẩn (circle method, kiểu "Berger table" dùng phổ biến ở các giải đấu) cho
    n "hạt giống" đánh số 1..n (n lẻ sẽ tự thêm 1 "nghỉ" ảo rồi bỏ qua các cặp dính "nghỉ"). Trả về
    list (a, b) với a < b, đúng thứ tự thi đấu TUẦN TỰ trên 1 bàn (vòng 1 trước, vòng 2 sau...) — đã
    qua bước sửa cục bộ (_reduce_back_to_back) để hạn chế tối đa việc 1 VĐV phải đánh 2 trận liên tiếp
    không có thời gian nghỉ, khi số lượng VĐV trong bảng cho phép tránh được điều đó."""
    seeds = list(range(1, n + 1))
    if n % 2 == 1:
        seeds.append(None)
    m = len(seeds)
    arr = seeds[:]
    order = []
    for _ in range(m - 1):
        for i in range(m // 2):
            a, b = arr[i], arr[m - 1 - i]
            if a is not None and b is not None:
                order.append((a, b) if a < b else (b, a))
        arr = [arr[0], arr[-1]] + arr[1:-1]
    return _reduce_back_to_back(order)


def handicap_text_for(rules, diff):
    if diff == 0:
        return "-"
    for r in rules:
        if diff >= r.min_diff and (r.max_diff is None or diff <= r.max_diff):
            return r.handicap_text or "-"
    return ""


def seeded_members(group):
    """Trả về list VĐV trong bảng, sắp theo "số báo danh" (Điểm giảm dần, đồng điểm theo Tên A→Z) —
    thứ tự này dùng xuyên suốt biên bản thi đấu VÀ khi bấm "Xếp trận đấu" (xem
    services.schedule_group_round_robin) để 2 tính năng luôn khớp nhau."""
    members = list(group.players.all())
    members.sort(key=lambda p: (-p.rating, p.name))
    return members


def build_record_context(group, *, start_time_str=None, interval_minutes=30):
    """Lắp dữ liệu cho biên bản 1 bảng đấu. Ném ValueError nếu bảng chưa đủ điều kiện (<2 VĐV)."""
    tournament = group.tournament
    members = seeded_members(group)
    if len(members) < 2:
        raise ValueError("Bảng cần có ít nhất 2 VĐV để in biên bản thi đấu.")
    seed_of = {p.id: i + 1 for i, p in enumerate(members)}
    by_seed = {i + 1: p for i, p in enumerate(members)}
    rating_of = {p.id: p.rating for p in members}

    is_co_chap = tournament.type == "co_chap"
    rules = list(HandicapRule.objects.all()) if is_co_chap else []

    # Các trận "đơn" đã hoàn thành trong bảng này, tra theo cặp VĐV (không quan tâm ai là A/B).
    completed = Match.objects.filter(
        group=group, mode="don", status=Match.COMPLETED, player_a2__isnull=True, player_b2__isnull=True,
    )
    match_by_pair = {}
    for m in completed:
        key = frozenset((m.player_a_id, m.player_b_id))
        if key not in match_by_pair:  # Match.Meta.ordering đã ưu tiên trận mới nhất trước
            match_by_pair[key] = m

    def result_from(pid_row, pid_col):
        m = match_by_pair.get(frozenset((pid_row, pid_col)))
        if not m:
            return ""
        if m.player_a_id == pid_row:
            return f"{m.sets_a}-{m.sets_b}"
        return f"{m.sets_b}-{m.sets_a}"

    # Bảng chéo + thống kê Thắng/Thua/Tỷ số/Hạng (tạm tính theo kết quả đã có).
    cross_rows = []
    stats = {p.id: {"w": 0, "l": 0, "sw": 0, "sl": 0} for p in members}
    for m in match_by_pair.values():
        a_won = m.sets_a > m.sets_b
        if m.player_a_id in stats:
            s = stats[m.player_a_id]
            s["w" if a_won else "l"] += 1
            s["sw"] += m.sets_a; s["sl"] += m.sets_b
        if m.player_b_id in stats:
            s = stats[m.player_b_id]
            s["w" if not a_won else "l"] += 1
            s["sw"] += m.sets_b; s["sl"] += m.sets_a
    any_result = len(match_by_pair) > 0
    ranked_ids = sorted(
        (p.id for p in members),
        key=lambda pid: (-stats[pid]["w"], -(stats[pid]["sw"] - stats[pid]["sl"]), -rating_of[pid]),
    ) if any_result else []
    rank_of = {pid: i + 1 for i, pid in enumerate(ranked_ids)}

    for p in members:
        cells = []
        for q in members:
            cells.append("" if p.id == q.id else result_from(p.id, q.id))
        s = stats[p.id]
        cross_rows.append({
            "seed": seed_of[p.id], "name": p.name, "cells": cells,
            "w": s["w"] if any_result else "", "l": s["l"] if any_result else "",
            "diff": (f"{s['sw']}-{s['sl']}" if any_result else ""),
            "rank": rank_of.get(p.id, "") if any_result else "",
        })

    start_minutes = None
    if start_time_str:
        try:
            hh, mm = start_time_str.split(":")
            start_minutes = int(hh) * 60 + int(mm)
        except (ValueError, AttributeError):
            start_minutes = None

    schedule = []
    for idx, (sa, sb) in enumerate(round_robin_pairs(len(members))):
        pa, pb = by_seed[sa], by_seed[sb]
        diff = abs(pa.rating - pb.rating)
        time_text = ""
        if start_minutes is not None:
            t = start_minutes + idx * (interval_minutes or 0)
            time_text = f"{(t // 60) % 24:02d}:{t % 60:02d}"
        schedule.append({
            "no": idx + 1, "label": f"{sa}-{sb}", "time": time_text,
            "name_a": pa.name, "rating_a": pa.rating, "name_b": pb.name, "rating_b": pb.rating,
            "handicap": (handicap_text_for(rules, diff) if is_co_chap else ""),
            "result": result_from(pa.id, pb.id),
        })

    return {
        "tournament_name": tournament.name,
        "tournament_date_text": vn_date_text(tournament.date),
        "group_name": group.name,
        "is_co_chap": is_co_chap,
        "members": [{"seed": seed_of[p.id], "name": p.name, "rating": p.rating} for p in members],
        "cross_rows": cross_rows,
        "schedule": schedule,
        "handicap_rules": [
            {
                "range_text": (f"{r.min_diff}-{r.max_diff}" if r.max_diff is not None else f">={r.min_diff}"),
                "handicap_text": r.handicap_text or "Không chấp",
            }
            for r in rules
        ],
    }


# ---------------------------------------------------------------- PDF (reportlab) ----------------------------------------------------------------
def render_pdf(ctx):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

    if "TTF-DejaVu" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("TTF-DejaVu", FONT_REGULAR_PATH))
        pdfmetrics.registerFont(TTFont("TTF-DejaVu-Bold", FONT_BOLD_PATH))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=landscape(A4),
        topMargin=12 * mm, bottomMargin=12 * mm, leftMargin=12 * mm, rightMargin=12 * mm,
    )
    title_style = ParagraphStyle("title", fontName="TTF-DejaVu-Bold", fontSize=14, alignment=1, leading=18)
    sub_style = ParagraphStyle("sub", fontName="TTF-DejaVu", fontSize=11, alignment=1, leading=14)
    h2_style = ParagraphStyle("h2", fontName="TTF-DejaVu-Bold", fontSize=12, leading=15)
    small_style = ParagraphStyle("small", fontName="TTF-DejaVu", fontSize=9, leading=12)

    story = [
        Paragraph(ctx["tournament_name"].upper(), title_style),
        Paragraph(ctx["tournament_date_text"], sub_style),
        Spacer(1, 6),
        Paragraph(f"BẢNG {ctx['group_name']}", h2_style),
        Spacer(1, 8),
    ]

    base_cell = ParagraphStyle("cell", fontName="TTF-DejaVu", fontSize=9, leading=11)
    head_cell = ParagraphStyle("head", fontName="TTF-DejaVu-Bold", fontSize=9, leading=11, alignment=1)

    def P(text, style=base_cell):
        return Paragraph(str(text) if text != "" else "&nbsp;", style)

    # ---- Bảng 1 + Bảng 2 cạnh nhau: GỘP thành 1 bảng duy nhất (có 1 cột đệm trống ở giữa) ----
    # Lưu ý kỹ thuật: reportlab KHÔNG áp dụng đúng hAlign (căn giữa trang) khi 1 Table chứa Table con
    # lồng bên trong ô của nó — đã kiểm chứng trực tiếp. Vì vậy không lồng 2 bảng con như trước, mà
    # ghép toàn bộ cột của cả 2 bảng vào 1 Table phẳng duy nhất để hAlign hoạt động chính xác.
    ROW_H = 12 * mm  # chiều cao cố định mỗi dòng (cả 3 bảng) — theo yêu cầu người dùng
    GAP_W = 8 * mm

    n = len(ctx["members"])
    header_row = (
        ["STT", "Tên VĐV", "Điểm", ""]
        + ["STT", "Tên VĐV"] + [str(i + 1) for i in range(n)] + ["Thắng", "Thua", "Tỷ số", "Hạng"]
    )
    combined_data = [header_row]
    for m, row in zip(ctx["members"], ctx["cross_rows"]):
        line = [P(m["seed"]), P(m["name"]), P(m["rating"]), ""]
        line += [P(row["seed"]), P(row["name"])]
        for i, cell in enumerate(row["cells"]):
            line.append(P("█" if i == row["seed"] - 1 else cell))
        line += [P(row["w"]), P(row["l"]), P(row["diff"]), P(row["rank"])]
        combined_data.append(line)

    t2_start = 4  # cột bắt đầu của Bảng 2 (sau 3 cột Bảng 1 + 1 cột đệm)
    t2_cross_start = t2_start + 2  # cột bắt đầu của vùng ma trận chéo "1..n"
    # Cột STT (Bảng 1 & Bảng 2): co vừa nội dung (số thứ tự + tiêu đề "STT") thay vì để quá rộng.
    # Cột "1..n, Thắng, Thua, Tỷ số, Hạng" (Bảng 2): đồng bộ bằng nhau, lấy độ rộng cột "Thắng" cũ
    # (13mm) làm chuẩn — theo yêu cầu người dùng.
    STT_W = 10 * mm
    T2_STD_W = 13 * mm
    combined_colwidths = (
        [STT_W, 55 * mm, 18 * mm, GAP_W]
        + [STT_W, 42 * mm] + [T2_STD_W] * n + [T2_STD_W] * 4
    )
    t12 = Table(combined_data, colWidths=combined_colwidths, rowHeights=[ROW_H] * len(combined_data))
    t12.hAlign = "CENTER"

    combined_style = [
        ("FONTNAME", (0, 0), (-1, -1), "TTF-DejaVu"),
        ("FONTNAME", (0, 0), (-1, 0), "TTF-DejaVu-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (2, -1), 0.6, colors.black),
        ("GRID", (t2_start, 0), (-1, -1), 0.6, colors.black),
        ("BACKGROUND", (0, 0), (2, 0), colors.whitesmoke),
        ("BACKGROUND", (t2_start, 0), (-1, 0), colors.whitesmoke),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("ALIGN", (1, 1), (1, -1), "LEFT"),
        ("ALIGN", (t2_start + 1, 1), (t2_start + 1, -1), "LEFT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        # Giảm đệm trên/dưới để dòng cao cố định 12mm vẫn đủ chỗ cho tiêu đề 2 dòng (vd "STT\nTrận đấu").
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    for i in range(n):
        combined_style.append(("BACKGROUND", (t2_cross_start + i, 1 + i), (t2_cross_start + i, 1 + i), colors.black))
    t12.setStyle(TableStyle(combined_style))

    story += [t12, Spacer(1, 10)]

    # ---- Bảng 3: lịch thi đấu ----
    sched_header = ["Trận đấu", "Giờ\nđấu", "Tên VĐV", "Tên VĐV", "Điểm\nchấp", "Ván 1", "Ván 2", "Ván 3", "Ván 4", "Ván 5", "Kết quả"]
    sched_data = [sched_header]
    for s in ctx["schedule"]:
        sched_data.append([
            P(s["label"]), P(s["time"]),
            P(f"{s['name_a']} ({s['rating_a']})"), P(f"{s['name_b']} ({s['rating_b']})"),
            P(s["handicap"] or ("-" if ctx["is_co_chap"] else "")),
            P(""), P(""), P(""), P(""), P(""), P(s["result"]),
        ])
    sched_colwidths = [16 * mm, 14 * mm, 55 * mm, 55 * mm, 14 * mm] + [14 * mm] * 5 + [16 * mm]
    t3 = Table(sched_data, colWidths=sched_colwidths, rowHeights=[ROW_H] * len(sched_data), repeatRows=1)
    t3.hAlign = "CENTER"
    sched_style = [
        ("FONTNAME", (0, 0), (-1, -1), "TTF-DejaVu"),
        ("FONTNAME", (0, 0), (-1, 0), "TTF-DejaVu-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.6, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("ALIGN", (2, 1), (3, -1), "LEFT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    t3.setStyle(TableStyle(sched_style))
    story += [t3, Spacer(1, 10)]

    if ctx["is_co_chap"] and ctx["handicap_rules"]:
        story.append(Paragraph("Chấp điểm:", ParagraphStyle("b", fontName="TTF-DejaVu-Bold", fontSize=9)))
        legend = " | ".join(f"{r['range_text']} = {r['handicap_text']}" for r in ctx["handicap_rules"])
        story.append(Paragraph(legend, small_style))

    doc.build(story)
    return buf.getvalue()


# ---------------------------------------------------------------- DOCX (python-docx) ----------------------------------------------------------------
def render_docx(ctx):
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, Mm
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    ROW_H_MM = 12  # chiều cao cố định mỗi dòng (cả 3 bảng) — theo yêu cầu người dùng

    def shade_cell(cell, color_hex):
        tcPr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), color_hex)
        tcPr.append(shd)

    def set_cell_text(cell, text, bold=False, align_center=True):
        cell.text = ""
        p = cell.paragraphs[0]
        if align_center:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run("" if text is None else str(text))
        run.font.size = Pt(9)
        run.font.bold = bold
        run.font.name = "Times New Roman"

    def set_fixed_row_height(table):
        # AT_LEAST (chứ không phải EXACTLY): đảm bảo mỗi dòng cao tối thiểu 12mm như yêu cầu, nhưng
        # vẫn tự giãn ra nếu nội dung (vd tiêu đề 2 dòng, tên VĐV dài bị xuống dòng) cần nhiều hơn —
        # tránh bị cắt/đè chữ, điều EXACTLY sẽ gây ra.
        for row in table.rows:
            row.height = Mm(ROW_H_MM)
            row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST

    def strip_leading_empty_paragraph(cell):
        # Mặc định mỗi ô có sẵn 1 đoạn văn rỗng — bỏ đi để bảng lồng bên trong không bị thụt xuống.
        p = cell.paragraphs[0]
        if not p.text:
            p._element.getparent().remove(p._element)

    def set_col_widths(table, widths_mm):
        # Word mặc định tự chia đều độ rộng cột theo nội dung ("AutoFit") — với bảng lồng trong 1 ô
        # của bảng khác, điều này làm cột "Tên VĐV" bị bóp quá hẹp, tên dài vỡ thành nhiều dòng rất
        # xấu. Phải set CẢ 2 chỗ: lưới cột của bảng (tblGrid, qua table.columns[i].width) LẪN width
        # từng ô (tcW, qua cell.width) — chỉ set 1 trong 2 sẽ khiến Word/LibreOffice bị lệch dữ liệu
        # giữa lưới cột và ô, gây tràn/lệch cột khi hiển thị.
        table.autofit = False
        table.allow_autofit = False
        for i, w in enumerate(widths_mm):
            table.columns[i].width = Mm(w)
        for row in table.rows:
            for i, w in enumerate(widths_mm):
                row.cells[i].width = Mm(w)

    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    # Đặt rõ khổ A4 ngang (297x210mm) — khổ giấy mặc định của python-docx là Letter (8.5x11in),
    # chỉ hoán đổi width/height của Letter sẽ ra Letter-ngang chứ không phải A4-ngang.
    section.page_width, section.page_height = Mm(297), Mm(210)
    for attr in ("top_margin", "bottom_margin", "left_margin", "right_margin"):
        setattr(section, attr, Mm(12))

    h = doc.add_paragraph()
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = h.add_run(ctx["tournament_name"].upper())
    r.bold = True; r.font.size = Pt(15); r.font.name = "Times New Roman"

    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = sub.add_run(ctx["tournament_date_text"])
    r.font.size = Pt(12); r.font.name = "Times New Roman"

    gtitle = doc.add_paragraph()
    r = gtitle.add_run(f"BẢNG {ctx['group_name']}")
    r.bold = True; r.font.size = Pt(13); r.font.name = "Times New Roman"
    doc.add_paragraph()

    # Bảng 1 + Bảng 2 lồng cạnh nhau trong 1 bảng "vỏ" vô hình (ô trái/phải), rồi căn giữa cả khối.
    # QUAN TRỌNG: phải gán width CỐ ĐỊNH cho chính 2 ô của bảng "vỏ" này (bằng đúng tổng độ rộng các
    # cột của bảng con bên trong) — nếu không, Word sẽ co nhỏ 2 bảng con lại để chia đều 50/50 trong
    # ô chứa chúng, làm cột "Tên VĐV" bị bóp hẹp và tên dài vỡ dòng xấu, dù bảng con đã đặt width.
    # Cột STT (Bảng 1 & Bảng 2): co vừa nội dung. Cột "1..n, Thắng, Thua, Tỷ số, Hạng" (Bảng 2): đồng
    # bộ bằng nhau, lấy độ rộng cột "Thắng" cũ (13mm) làm chuẩn — khớp với render_pdf ở trên.
    STT_W_MM = 10
    T2_STD_W_MM = 13
    T1_TOTAL_W = STT_W_MM + 55 + 18
    T2_TOTAL_W = STT_W_MM + 42 + T2_STD_W_MM * (len(ctx["members"]) + 4)
    outer = doc.add_table(rows=1, cols=2)
    outer.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_col_widths(outer, [T1_TOTAL_W, T2_TOTAL_W])
    outer_cells = outer.rows[0].cells

    # Bảng 1
    strip_leading_empty_paragraph(outer_cells[0])
    t1 = outer_cells[0].add_table(rows=1, cols=3)
    t1.style = "Table Grid"
    for i, h_ in enumerate(["STT", "Tên VĐV", "Điểm"]):
        set_cell_text(t1.rows[0].cells[i], h_, bold=True)
    for m in ctx["members"]:
        row = t1.add_row().cells
        set_cell_text(row[0], m["seed"]); set_cell_text(row[1], m["name"], align_center=False); set_cell_text(row[2], m["rating"])
    set_fixed_row_height(t1)
    set_col_widths(t1, [STT_W_MM, 55, 18])

    # Bảng 2 (bảng chéo)
    n = len(ctx["members"])
    cols = 2 + n + 4
    strip_leading_empty_paragraph(outer_cells[1])
    t2 = outer_cells[1].add_table(rows=1, cols=cols)
    t2.style = "Table Grid"
    headers = ["STT", "Tên VĐV"] + [str(i + 1) for i in range(n)] + ["Thắng", "Thua", "Tỷ số", "Hạng"]
    for i, h_ in enumerate(headers):
        set_cell_text(t2.rows[0].cells[i], h_, bold=True)
    for row in ctx["cross_rows"]:
        cells = t2.add_row().cells
        set_cell_text(cells[0], row["seed"]); set_cell_text(cells[1], row["name"], align_center=False)
        for i, val in enumerate(row["cells"]):
            c = cells[2 + i]
            if i == row["seed"] - 1:
                shade_cell(c, "000000")
                set_cell_text(c, "")
            else:
                set_cell_text(c, val)
        set_cell_text(cells[2 + n], row["w"]); set_cell_text(cells[3 + n], row["l"])
        set_cell_text(cells[4 + n], row["diff"]); set_cell_text(cells[5 + n], row["rank"])
    set_fixed_row_height(t2)
    set_col_widths(t2, [STT_W_MM, 42] + [T2_STD_W_MM] * n + [T2_STD_W_MM] * 4)

    doc.add_paragraph()

    # Bảng 3: lịch thi đấu
    t3_headers = ["Trận đấu", "Giờ đấu", "Tên VĐV", "Tên VĐV", "Điểm chấp", "Ván 1", "Ván 2", "Ván 3", "Ván 4", "Ván 5", "Kết quả"]
    t3 = doc.add_table(rows=1, cols=len(t3_headers))
    t3.style = "Table Grid"
    t3.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, h_ in enumerate(t3_headers):
        set_cell_text(t3.rows[0].cells[i], h_, bold=True)
    for s in ctx["schedule"]:
        cells = t3.add_row().cells
        set_cell_text(cells[0], s["label"]); set_cell_text(cells[1], s["time"])
        set_cell_text(cells[2], f"{s['name_a']} ({s['rating_a']})", align_center=False)
        set_cell_text(cells[3], f"{s['name_b']} ({s['rating_b']})", align_center=False)
        set_cell_text(cells[4], s["handicap"] or ("-" if ctx["is_co_chap"] else ""))
        for i in range(5):
            set_cell_text(cells[5 + i], "")
        set_cell_text(cells[10], s["result"])
    set_fixed_row_height(t3)
    set_col_widths(t3, [16, 14, 55, 55, 14, 14, 14, 14, 14, 14, 16])

    if ctx["is_co_chap"] and ctx["handicap_rules"]:
        doc.add_paragraph()
        p = doc.add_paragraph()
        r = p.add_run("Chấp điểm:")
        r.bold = True; r.font.size = Pt(10); r.font.name = "Times New Roman"
        legend = " | ".join(f"{rr['range_text']} = {rr['handicap_text']}" for rr in ctx["handicap_rules"])
        p2 = doc.add_paragraph()
        r2 = p2.add_run(legend)
        r2.font.size = Pt(9.5); r2.font.name = "Times New Roman"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
