"""PDF export (ReportLab). One landscape A4 page per timetable, ready to print and pin up."""
import io
from datetime import datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import services
from models import Allocation, Faculty, Room, Section, Subject, db

RED, DEEP, INK, MUTED, LINE = (colors.HexColor(h) for h in
                               ("#b3261e", "#861a13", "#2a1a16", "#7b6a5e", "#d8c9ae"))
TINTS = [colors.HexColor(h) for h in
         ("#f3d9d3", "#efe0c4", "#e9c6bb", "#f6e8cf", "#ecd2c4", "#e5dcc2", "#f0cfc7", "#e8d5b5")]

H1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=17, textColor=DEEP, leading=21)
SUB = ParagraphStyle("sub", fontName="Helvetica", fontSize=9, textColor=MUTED, leading=12)
HEAD = ParagraphStyle("head", fontName="Helvetica-Bold", fontSize=8, textColor=INK, alignment=1, leading=10)
CELL = ParagraphStyle("cell", fontName="Helvetica", fontSize=7.4, textColor=INK, leading=9)
LEG = ParagraphStyle("leg", fontName="Helvetica", fontSize=7.6, textColor=INK, leading=10)


def _esc(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _page(cfg, college, title, rows, legend, columns, groups):
    """Flowables for one timetable page. `columns` / `groups` come from services.columns_for."""
    nc = len(columns)
    pos = {c["p"]: k + 1 for k, c in enumerate(columns) if c["p"] is not None}   # period -> table column
    head1 = [""] + [""] * nc
    head2 = [""] * (nc + 1)
    shift_spans, k = [], 1
    for name, n in groups:
        if name:
            head1[k] = Paragraph(f"<b>{_esc(name)}</b>", HEAD)
            shift_spans.append(("SPAN", (k, 0), (k + n - 1, 0)))
        k += n
    for c in columns:
        if c["p"] is not None:
            head2[pos[c["p"]]] = Paragraph(
                f"{c['label']}<br/><font size=6.5 color='#7b6a5e'>{c['time']}</font>", HEAD)
    data, spans, styles = [head1, head2], list(shift_spans), []

    for d, cells in rows.items():
        r = d + 2
        row = [Paragraph(f"<b>{cfg.DAYS[d]}</b>", HEAD)] + [""] * nc
        for p, c in enumerate(cells):
            if p not in pos or not c or c == "skip":
                continue
            x = pos[p]
            row[x] = Paragraph(
                f"<b>{_esc(c['code'])}</b><br/>{_esc(c['name'])}<br/>"
                f"<font color='#7b6a5e'>{_esc(c['extra'])}</font>", CELL)
            styles.append(("BACKGROUND", (x, r), (x + c["span"] - 1, r), TINTS[c["color"]]))
            if c["span"] > 1:
                spans.append(("SPAN", (x, r), (x + c["span"] - 1, r)))
            if c["kind"] == "lab":
                styles.append(("LINEBEFORE", (x, r), (x, r), 2.2, RED))
        data.append(row)

    gaps = [k + 1 for k, c in enumerate(columns) if c["p"] is None]
    usable = landscape(A4)[0] - 24 * mm
    gap_w = 5 * mm
    real = nc - len(gaps)
    cell_w = (usable - 16 * mm - gap_w * len(gaps)) / real
    widths = [16 * mm] + [gap_w if c["p"] is None else cell_w for c in columns]
    table = Table(data, colWidths=widths, rowHeights=[7 * mm, 11 * mm] + [22 * mm] * len(rows))
    gap_style = [("BACKGROUND", (g, 0), (g, -1), colors.HexColor("#eadfca")) for g in gaps]
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 0), (-1, 1), colors.HexColor("#f4ede1")),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        *gap_style, *spans, *styles]))

    flow = [Paragraph(_esc(college), SUB), Paragraph(_esc(title), H1),
            Paragraph(f"Weekly timetable · generated {datetime.now():%d %b %Y}", SUB),
            Spacer(1, 6 * mm), table]
    if legend:
        flow += [Spacer(1, 5 * mm), Paragraph("<b>Subjects</b>", LEG)]
        flow += [Paragraph(_esc(line), LEG) for line in legend]
    return flow


def build_pdf(cfg, college, view, ids):
    """`view` is section|faculty|room, `ids` the entity ids to include (one page each)."""
    model = {"section": Section, "faculty": Faculty, "room": Room}[view]
    story = []
    for i, entity_id in enumerate(ids):
        entity = db.session.get(model, entity_id)
        if not entity:
            continue
        legend = []
        if view == "section":
            legend = [f"{s.code}  {s.name}  -  {s.faculty.name}"
                      for s in Subject.query.filter_by(section_id=entity.id).order_by(Subject.code)]
        label = {"section": "Section", "faculty": "Faculty", "room": "Room"}[view]
        columns, groups = services.columns_for(view, entity, cfg)
        story += _page(cfg, college, f"{label}: {entity.name}",
                       services.grid_for(view, entity.id, cfg), legend, columns, groups)
        if i < len(ids) - 1:
            story.append(PageBreak())
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                      topMargin=10 * mm, bottomMargin=10 * mm, title="Timetable").build(story)
    return buf.getvalue()


# ----------------------------------------------- college printout format ----
ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]
INK_LINE = colors.HexColor("#3a2a24")
P_TITLE = ParagraphStyle("pt", fontName="Helvetica-Bold", fontSize=14, textColor=DEEP, leading=17, alignment=1)
P_DEPT = ParagraphStyle("pd", fontName="Helvetica-Bold", fontSize=10.5, textColor=INK, leading=13, alignment=1)
P_CLASS = ParagraphStyle("pc", fontName="Helvetica-Bold", fontSize=10, textColor=INK, leading=13, alignment=1)
P_SMALL = ParagraphStyle("ps", fontName="Helvetica", fontSize=8.2, textColor=MUTED, leading=11, alignment=1)
P_CODE = ParagraphStyle("pcode", fontName="Helvetica-Bold", fontSize=8.8, textColor=INK, leading=10, alignment=1)
P_FAC = ParagraphStyle("pfac", fontName="Helvetica", fontSize=8, textColor=MUTED, leading=10, alignment=1)
P_TH = ParagraphStyle("pth", fontName="Helvetica-Bold", fontSize=8.4, textColor=INK, leading=10, alignment=1)
P_TD = ParagraphStyle("ptd", fontName="Helvetica", fontSize=7.4, textColor=INK, leading=8.8)
P_TDB = ParagraphStyle("ptdb", fontName="Helvetica-Bold", fontSize=8, textColor=INK, leading=10)


def faculty_abbreviations():
    """{faculty id: printed abbreviation}. Two people with the same one get 2, 3... added."""
    seen, out = {}, {}
    for f in Faculty.query.order_by(Faculty.name):
        base = f.abbr
        seen[base] = seen.get(base, 0) + 1
        out[f.id] = base if seen[base] == 1 else f"{base}{seen[base]}"
    return out


def _printout_page(cfg, college, dept, section):
    abbr = faculty_abbreviations()
    columns, _ = services.columns_for("section", section, cfg)
    pos = {c["p"]: k + 1 for k, c in enumerate(columns) if c["p"] is not None}
    nc = len(columns)

    # who sits where: (day, start) -> allocations (parallel electives share one cell)
    at = {}
    for a in (Allocation.query.join(Subject).filter(Subject.section_id == section.id)
              .order_by(Allocation.day, Allocation.start)):
        at.setdefault((a.day, a.start), []).append(a)

    head = [Paragraph("Day / Period", P_TH)] + [""] * nc
    sub = [""] * (nc + 1)
    for c in columns:
        if c["p"] is not None:
            head[pos[c["p"]]] = Paragraph(ROMAN[c["p"] % cfg.PER_SHIFT], P_TH)
            sub[pos[c["p"]]] = Paragraph(c["time"], P_FAC)
    data, spans, styles = [head, sub], [("SPAN", (0, 0), (0, 1))], []
    for d in range(len(cfg.DAYS)):
        r = d + 2
        row = [Paragraph(f"<b>{_esc(cfg.DAYS[d])}</b>", P_TH)] + [""] * nc
        for c in columns:
            p = c["p"]
            if p is None or (d, p) not in at:
                continue
            group = at[(d, p)]
            codes, people = [], []
            for a in group:
                if a.subject.code not in codes:
                    codes.append(a.subject.code)
                people.append("/".join(abbr[t.id] for t in a.subject.teachers))
            x, span = pos[p], group[0].length
            row[x] = [Paragraph(_esc(" / ".join(codes)), P_CODE),
                      Paragraph(_esc(" | ".join(people)), P_FAC)]
            if span > 1:
                spans.append(("SPAN", (x, r), (x + span - 1, r)))
            if group[0].subject.kind == "lab":
                styles.append(("BACKGROUND", (x, r), (x + span - 1, r), colors.HexColor("#f3e6d0")))
        data.append(row)

    gaps = [k + 1 for k, c in enumerate(columns) if c["p"] is None]
    usable = landscape(A4)[0] - 24 * mm
    day_w, gap_w = 24 * mm, 4 * mm
    cell_w = (usable - day_w - gap_w * len(gaps)) / (nc - len(gaps))
    widths = [day_w] + [gap_w if c["p"] is None else cell_w for c in columns]
    grid = Table(data, colWidths=widths, rowHeights=[6 * mm, 5 * mm] + [11 * mm] * len(cfg.DAYS))
    grid.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.8, INK_LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 0), (-1, 1), colors.HexColor("#f4ede1")),
        ("BACKGROUND", (0, 2), (0, -1), colors.HexColor("#f4ede1")),
        *[("BACKGROUND", (g, 0), (g, -1), colors.HexColor("#eadfca")) for g in gaps],
        *spans, *styles]))

    # legend: subjects on the left, faculty on the right (one table, so it can split across pages)
    subjects = Subject.query.filter_by(section_id=section.id).order_by(Subject.code).all()
    seen, left = set(), []
    for s in subjects:
        if s.code in seen:
            continue
        seen.add(s.code)
        same = [x for x in subjects if x.code == s.code]
        names = " / ".join(dict.fromkeys(x.name for x in same))
        people = ", ".join(dict.fromkeys(abbr[t.id] for x in same for t in x.teachers))
        left.append([Paragraph(f"<b>{_esc(s.code)}</b>", P_TD), Paragraph(_esc(names), P_TD),
                     Paragraph(str(s.hours_per_week), P_TD), Paragraph(_esc(people), P_TD)])
    staff = {}
    for s in subjects:
        for t in s.teachers:
            staff[t.id] = t
    right = [[Paragraph(f"<b>{_esc(abbr[t.id])}</b>", P_TD), Paragraph(_esc(t.name), P_TD)]
             for t in sorted(staff.values(), key=lambda t: abbr[t.id])]
    n = max(len(left), len(right))
    left += [["", "", "", ""]] * (n - len(left))
    right += [["", ""]] * (n - len(right))
    legend = [[Paragraph("Code", P_TH), Paragraph("Subject", P_TH), Paragraph("Hrs", P_TH),
               Paragraph("Faculty", P_TH), "", Paragraph("Abbr.", P_TH), Paragraph("Faculty name", P_TH)]]
    legend += [l + [""] + r for l, r in zip(left, right)]
    lw = [30 * mm, 60 * mm, 11 * mm, 34 * mm, 6 * mm, 14 * mm, usable - 155 * mm]
    leg = Table(legend, colWidths=lw, repeatRows=1)
    leg.setStyle(TableStyle([
        ("GRID", (0, 0), (3, -1), 0.5, LINE), ("GRID", (5, 0), (6, -1), 0.5, LINE),
        ("BACKGROUND", (0, 0), (3, 0), colors.HexColor("#f4ede1")),
        ("BACKGROUND", (5, 0), (6, 0), colors.HexColor("#f4ede1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.2)]))

    shift = cfg.SHIFT_NAMES[min(section.shift or 0, cfg.N_SHIFTS - 1)]
    return [Paragraph(_esc(college.upper()), P_TITLE), Paragraph(_esc(dept), P_DEPT),
            Spacer(1, 1.5 * mm),
            Paragraph(f"{_esc(section.name)} &nbsp;·&nbsp; {section.strength} students &nbsp;·&nbsp; {_esc(shift)}",
                      P_CLASS),
            Paragraph(f"Time table · printed {datetime.now():%d %b %Y}", P_SMALL),
            Spacer(1, 3 * mm), grid, Spacer(1, 4 * mm), leg]


def build_printout(cfg, college, dept, section_ids):
    """The college's own printed format: Day-order rows, roman-numeral periods, then the
    subject list and the faculty abbreviations. One page per section."""
    story = []
    for i, sid in enumerate(section_ids):
        section = db.session.get(Section, sid)
        if not section:
            continue
        if story:
            story.append(PageBreak())
        story += _printout_page(cfg, college, dept, section)
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                      topMargin=9 * mm, bottomMargin=9 * mm, title="Time table").build(story)
    return buf.getvalue()