"""Monthly cargo report (Reports page): the boxes of one Box ID month as an Excel (.xlsx) or PDF file.

A box belongs to the month of its Box ID (Japan time, e.g. NOV26-GN-1 -> November 2026); older boxes without a monthly
ID (GN-3) use the month they were created in, Japan time. One row per item, the golf bag first, then a "Box total"
row (Bag + Items + Cargo fee) per box, and at the end the totals (Report.total_rows) and the number of boxes per cargo company.
Yen only: the report has no customer names and no Kyat amounts, so the Japan sender gets the same file.

Both writers are pure Python (openpyxl, reportlab) – they work on PythonAnywhere's free plan.
"""
import datetime
import io
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from django.contrib.staticfiles import finders
from django.db.models import Q
from django.utils import timezone

from .models import JAPAN_TZ, MONTHS, MONTH_NAMES, Box

HEADERS = ["No.", "Box ID", "Cargo", "Cargo fee (¥)", "Item No", "Item", "Details", "Qty",
           "Unit price (¥)", "Amount (¥)", "Status"]


def default_month(today=None):
    """Last month (Japan time): (year, month)."""
    today = today or timezone.now().astimezone(JAPAN_TZ).date()
    first = today.replace(day=1) - datetime.timedelta(days=1)
    return first.year, first.month


def yen(n):
    return "" if n is None else f"¥{n:,}"


@dataclass
class Line:
    no: int
    item: str
    details: str
    qty: int
    unit: str
    unit_price: int | None          # None when there is no price, or when pieces have different prices
    pieces: list
    amount: int | None
    is_bag: bool


@dataclass
class ReportBox:
    pk: int
    no: int
    box_id: str
    cargo: str
    status: str
    fee: int
    bag: int
    items_total: int
    total: int
    lines: list = field(default_factory=list)

    @property
    def item_count(self):
        """Item rows including the golf bag (like "Item total (include bag)")."""
        return len(self.lines)


@dataclass
class Report:
    year: int
    month: int
    made_at: datetime.datetime
    boxes: list
    per_cargo: list                  # [(cargo label, boxes, total ¥)]

    @property
    def title(self):
        return f"AGOM {MONTH_NAMES[self.month - 1]} {self.year} Cargo Report"

    @property
    def filename_stem(self):
        return f"AGOM-{self.year}-{self.month:02d}-Cargo-Report"

    @property
    def made_line(self):
        local = timezone.localtime(self.made_at)
        return f"Made on {local.day} {local:%b %Y, %H:%M} ({timezone.get_current_timezone_name()})"

    @property
    def totals(self):
        """Grand totals. A golf bag is a JapanItem row with is_bag=True, so "items_with_bags" counts item rows (one
        per Item No, whatever the qty) including the bags; the prices are the line totals (amount × qty, or the sum
        of the piece prices), with no price / no cargo fee counted as ¥0. total = bags + items + cargo fees."""
        lines = [l for b in self.boxes for l in b.lines]
        return {
            "total": sum(b.total for b in self.boxes),
            "boxes": len(self.boxes),
            "items_with_bags": len(lines),
            "bags_yen": sum(b.bag for b in self.boxes),
            "items_yen": sum(b.items_total for b in self.boxes),
            "fees": sum(b.fee for b in self.boxes),
        }

    @property
    def total_rows(self):
        """The totals section, in this order, the same in the PDF, the Excel file and on the page:
        [(label, value, is ¥)]."""
        t = self.totals
        return [("Total", t["total"], True), ("Boxes total", t["boxes"], False),
                ("Item total (include bag)", t["items_with_bags"], False), ("Bags price", t["bags_yen"], True),
                ("Items price", t["items_yen"], True), ("Cargo fees", t["fees"], True)]


def month_boxes(boxes, year, month):
    """Boxes of one Box ID month. boxes: the queryset the viewer may see (views.visible_boxes)."""
    period = f"{MONTHS[month - 1]}{year % 100:02d}"
    start = datetime.datetime(year, month, 1, tzinfo=JAPAN_TZ)
    end = datetime.datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=JAPAN_TZ)
    legacy = Q(period="", created_at__gte=start, created_at__lt=end)
    return (boxes.filter(Q(period=period) | legacy).select_related("cargo")
            .prefetch_related("items").order_by("cargo__code", "seq", "box_no", "id"))


def _details(item):
    bits = ["Golf bag" if item.is_bag else item.club_label, item.color if item.is_bag else "",
            item.flex and f"Flex {item.flex}", item.get_condition_display(), item.note]
    return " · ".join(b for b in bits if b)


def build_report(boxes, year, month):
    out, per_cargo = [], {}
    for n, box in enumerate(month_boxes(boxes, year, month), start=1):
        items = list(box.items.all())                       # ordered: the bag first, then the items inside it
        money = box.money(items)
        rb = ReportBox(pk=box.pk, no=n, box_id=box.label, cargo=f"{box.cargo.name} ({box.cargo.code})",
                       status=box.get_status_display(), fee=money["cargo_fee"], bag=money["bag"],
                       items_total=money["items"], total=money["total"])
        for i, item in enumerate(items, start=1):
            rb.lines.append(Line(
                no=i, item=item.item_name or item.title, details=_details(item), qty=item.qty,
                unit="bag" if item.is_bag else item.get_quantity_unit_display(),
                unit_price=None if item.piece_prices else item.price_jpy, pieces=list(item.piece_prices or []),
                amount=item.line_total, is_bag=item.is_bag))
        out.append(rb)
        c = per_cargo.setdefault(rb.cargo, [0, 0])
        c[0] += 1
        c[1] += rb.total
    return Report(year=year, month=month, made_at=timezone.now(), boxes=out,
                  per_cargo=[(k, v[0], v[1]) for k, v in sorted(per_cargo.items())])


# --- Excel -----------------------------------------------------------------------------------------------------
YEN_FORMAT = '"¥"#,##0'


def to_xlsx(report):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = f"{MONTHS[report.month - 1].title()} {report.year}"
    green, sage = PatternFill("solid", fgColor="E3F1E6"), PatternFill("solid", fgColor="EEF5E3")
    thin = Side(style="thin", color="C9D8C2")
    top_line = Border(top=Side(style="medium", color="3A7D52"))
    ws["A1"] = report.title
    ws["A1"].font = Font(size=16, bold=True)
    ws["A2"] = report.made_line
    ws["A2"].font = Font(italic=True, color="5B6B60")
    header_row = 4
    for col, name in enumerate(HEADERS, start=1):
        cell = ws.cell(row=header_row, column=col, value=name)
        cell.font = Font(bold=True)
        cell.fill = green
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    r = header_row + 1
    if not report.boxes:
        ws.cell(row=r, column=1, value="No boxes in this month").font = Font(italic=True)
        r += 1
    for box in report.boxes:
        first = r
        for line in box.lines or [None]:
            if line:
                ws.cell(row=r, column=5, value=line.no)
                ws.cell(row=r, column=6, value=line.item)
                ws.cell(row=r, column=7, value=line.details)
                ws.cell(row=r, column=8, value=f"{line.qty} {line.unit}")
                if line.pieces:                                # different prices: each piece's price
                    ws.cell(row=r, column=9, value=" + ".join(yen(p) for p in line.pieces))
                else:
                    ws.cell(row=r, column=9, value=line.unit_price).number_format = YEN_FORMAT
                ws.cell(row=r, column=10, value=line.amount).number_format = YEN_FORMAT
            r += 1
        last = r - 1
        for col, value in ((1, box.no), (2, box.box_id), (3, box.cargo), (4, box.fee), (11, box.status)):
            cell = ws.cell(row=first, column=col, value=value)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if col == 4:
                cell.number_format = YEN_FORMAT
            if last > first:
                ws.merge_cells(start_row=first, start_column=col, end_row=last, end_column=col)
        for col in range(1, len(HEADERS) + 1):
            ws.cell(row=first, column=col).border = top_line
        ws.cell(row=r, column=6, value="Box total (Bag + Items + Cargo fee)").font = Font(bold=True)
        ws.cell(row=r, column=7, value=f"{yen(box.bag)} + {yen(box.items_total)} + {yen(box.fee)}")
        total = ws.cell(row=r, column=10, value=box.total)
        total.number_format, total.font = YEN_FORMAT, Font(bold=True)
        for col in range(1, len(HEADERS) + 1):
            ws.cell(row=r, column=col).fill = sage
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="Totals").font = Font(bold=True, size=12)
    r += 1
    for label, value, money in report.total_rows:
        ws.cell(row=r, column=2, value=label).font = Font(bold=label == "Total")
        cell = ws.cell(row=r, column=4, value=value)
        if money:
            cell.number_format = YEN_FORMAT
        cell.font = Font(bold=label == "Total")
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="Boxes per cargo").font = Font(bold=True, size=12)
    r += 1
    for label, count, total in report.per_cargo:
        ws.cell(row=r, column=2, value=label)
        ws.cell(row=r, column=3, value=f"{count} box{'es' if count != 1 else ''}")
        ws.cell(row=r, column=4, value=total).number_format = YEN_FORMAT
        r += 1
    for col, width in zip(range(1, 12), (6, 16, 24, 14, 8, 30, 44, 10, 18, 14, 12)):
        ws.column_dimensions[get_column_letter(col)].width = width
    for row in ws.iter_rows(min_row=header_row + 1, max_row=r):
        for cell in row:
            if cell.column in (6, 7):
                cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{header_row}:{header_row}"
    ws.oddFooter.center.text = "Page &P of &N"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --- PDF -------------------------------------------------------------------------------------------------------
def _pdf_text(text):
    """Helvetica covers Latin-1 / Windows-1252 (¥ ° · × – …); anything else is swapped or shown as "?"."""
    text = str(text or "").replace("″", '"').replace("′", "'")
    return escape(text.encode("cp1252", "replace").decode("cp1252"))


def to_pdf(report):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, primary = colors.HexColor("#1F3A2B"), colors.HexColor("#3A7D52")
    mint, sage, line = colors.HexColor("#E3F1E6"), colors.HexColor("#EEF5E3"), colors.HexColor("#C9D8C2")
    styles = getSampleStyleSheet()
    cell = ParagraphStyle("cell", parent=styles["Normal"], fontName="Helvetica", fontSize=7.5, leading=9, textColor=ink)
    bold = ParagraphStyle("bold", parent=cell, fontName="Helvetica-Bold")
    head = ParagraphStyle("head", parent=bold, alignment=1)
    right = ParagraphStyle("right", parent=cell, alignment=2)
    right_bold = ParagraphStyle("rightb", parent=bold, alignment=2)
    P = lambda t, s=cell: Paragraph(_pdf_text(t), s)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=14 * mm, title=report.title, author="AGOM Cargo Tracker")
    story = []
    logo_path = finders.find("img/display/3d-logo.png")
    title = Paragraph(_pdf_text(report.title), ParagraphStyle("t", parent=styles["Title"], fontSize=18, leading=22,
                                                              alignment=0, textColor=ink, spaceAfter=2))
    made = Paragraph(_pdf_text(report.made_line), ParagraphStyle("m", parent=cell, fontSize=9,
                                                                textColor=colors.HexColor("#5B6B60")))
    if logo_path:
        head_table = Table([[Image(logo_path, width=16 * mm, height=16 * mm), [title, made]]],
                           colWidths=[20 * mm, None])
        head_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        story.append(head_table)
    else:
        story += [title, made]
    story.append(Spacer(1, 5 * mm))

    widths = [x * mm for x in (9, 24, 32, 19, 11, 48, 77, 15, 22, 19, 17)]
    data = [[P(h, head) for h in HEADERS]]
    style = [("BACKGROUND", (0, 0), (-1, 0), mint), ("LINEBELOW", (0, 0), (-1, 0), 0.8, primary),
             ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]
    if not report.boxes:
        data.append([P("No boxes in this month")] + [""] * (len(HEADERS) - 1))
        style.append(("SPAN", (0, 1), (-1, 1)))
    for box in report.boxes:
        first = len(data)
        for k, ln in enumerate(box.lines or [None]):
            row = ([P(box.no), P(box.box_id, bold), P(box.cargo), P(yen(box.fee), right)]
                   if k == 0 else [""] * 4)                    # box columns only on the box's first row
            if ln:
                unit = " + ".join(yen(p) for p in ln.pieces) if ln.pieces else yen(ln.unit_price)
                row += [P(ln.no), P(ln.item), P(ln.details), P(f"{ln.qty} {ln.unit}"), P(unit, right),
                        P(yen(ln.amount), right)]
            else:
                row += [""] * 6
            row.append(P(box.status) if k == 0 else "")
            data.append(row)
        style.append(("LINEABOVE", (0, first), (-1, first), 0.8, primary))
        data.append([""] * 5 + [P("Box total (Bag + Items + Cargo fee)", bold),
                                P(f"{yen(box.bag)} + {yen(box.items_total)} + {yen(box.fee)}"), "", "",
                                P(yen(box.total), right_bold), ""])
        style += [("BACKGROUND", (0, len(data) - 1), (-1, len(data) - 1), sage)]
    table = Table(data, colWidths=widths, repeatRows=1)          # the header row repeats on every page
    table.setStyle(TableStyle(style + [("LINEBELOW", (0, -1), (-1, -1), 0.5, line)]))
    story.append(table)

    story.append(Spacer(1, 6 * mm))
    totals = [[P("Totals", bold), ""]] + [
        [P(label, bold if label == "Total" else cell), P(yen(value) if money else value,
                                                         right_bold if label == "Total" else right)]
        for label, value, money in report.total_rows]
    per_cargo = [[P("Boxes per cargo", bold), "", ""]] + [
        [P(label), P(f"{count} box{'es' if count != 1 else ''}", right), P(yen(total), right)]
        for label, count, total in report.per_cargo]
    grid = TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.8, primary), ("VALIGN", (0, 0), (-1, -1), "TOP")])
    summary = Table([[Table(totals, colWidths=[45 * mm, 30 * mm], style=grid),
                      Table(per_cargo, colWidths=[55 * mm, 22 * mm, 28 * mm], style=grid)]],
                    colWidths=[90 * mm, 110 * mm], hAlign="LEFT")
    summary.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story.append(summary)

    def page_number(canvas, doc_):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#5B6B60"))
        canvas.drawString(12 * mm, 7 * mm, _pdf_text(report.title).replace("&amp;", "&"))
        canvas.drawRightString(landscape(A4)[0] - 12 * mm, 7 * mm, f"Page {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=page_number, onLaterPages=page_number)
    return buf.getvalue()
