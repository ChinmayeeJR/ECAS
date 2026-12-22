"""Report generation: every report is built once as structured data, then rendered to
PDF (ReportLab, with header, generation date and 'Page x of y'), Excel (openpyxl) or CSV."""
import csv
import io
from collections import defaultdict
from datetime import datetime

from flask import current_app
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..extensions import db
from ..models import (
    Department, Examination, ExamSlot, Faculty, InvigilationDuty, Room, RoomAllocation, Semester, Student, Subject,
    TimetableEntry,
)
from . import invigilation_service, room_service, seating_service

NAVY = colors.HexColor("#1b2559")
TEAL = colors.HexColor("#0fa3a3")
ZEBRA = colors.HexColor("#f3f5fb")

REPORTS = {
    "timetable": {"title": "Complete Examination Timetable", "params": [], "icon": "bi-calendar3"},
    "timetable_department": {"title": "Department-wise Examination Timetable", "params": ["department_id"],
                             "icon": "bi-building"},
    "timetable_semester": {"title": "Semester-wise Examination Timetable", "params": ["semester_id"],
                           "icon": "bi-layers"},
    "timetable_student": {"title": "Student-wise Examination Timetable", "params": ["student_id"],
                          "icon": "bi-person-lines-fill"},
    "seating_room": {"title": "Room-wise Seating Arrangement", "params": ["room_id?"], "icon": "bi-grid-3x3-gap"},
    "seating_student": {"title": "Student-wise Seating Details", "params": ["student_id?"], "icon": "bi-person-badge"},
    "seating_subject": {"title": "Subject-wise Seating List", "params": ["subject_id?"], "icon": "bi-journal-text"},
    "seating_department": {"title": "Department-wise Seating List", "params": ["department_id?"],
                           "icon": "bi-diagram-3"},
    "invigilation": {"title": "Faculty Invigilation Duty Report", "params": ["faculty_id?"], "icon": "bi-person-video3"},
    "workload": {"title": "Faculty Workload Report", "params": [], "icon": "bi-bar-chart"},
    "room_utilization": {"title": "Room Utilization Report", "params": [], "icon": "bi-pie-chart"},
    "clash": {"title": "Clash Detection Report", "params": [], "icon": "bi-shield-check"},
    "summary": {"title": "Examination Session Summary", "params": [], "icon": "bi-clipboard-data"},
}


class ReportData:
    def __init__(self, title, version, filters=None, landscape_mode=True):
        self.title = title
        self.version = version
        self.session = version.session
        self.filters = filters or {}
        self.sections = []
        self.landscape = landscape_mode

    def section(self, heading, columns, rows, widths=None):
        self.sections.append({"heading": heading, "columns": columns, "rows": rows, "widths": widths})


def _slot_txt(slot):
    return f"{slot.exam_date.strftime('%d-%m-%Y (%a)')}", f"{slot.start_time.strftime('%H:%M')}-{slot.end_time.strftime('%H:%M')}"


def _timetable_rows(version, department_id=None, semester_id=None):
    q = (db.session.query(TimetableEntry, Examination, Subject, ExamSlot, Department, Semester)
         .join(Examination, Examination.id == TimetableEntry.exam_id)
         .join(Subject, Subject.id == Examination.subject_id)
         .join(ExamSlot, ExamSlot.id == TimetableEntry.slot_id)
         .join(Department, Department.id == Subject.department_id)
         .join(Semester, Semester.id == Subject.semester_id)
         .filter(TimetableEntry.version_id == version.id))
    if department_id:
        q = q.filter(Subject.department_id == department_id)
    if semester_id:
        q = q.filter(Subject.semester_id == semester_id)
    counts = defaultdict(int)
    rooms = defaultdict(list)
    for a in RoomAllocation.query.filter_by(version_id=version.id).all():
        counts[a.exam_id] += a.allocated_count
        rooms[a.exam_id].append(a.room.room_number)
    rows = []
    for entry, exam, subj, slot, dept, sem in q.order_by(ExamSlot.exam_date, ExamSlot.start_time, Subject.code):
        d, t = _slot_txt(slot)
        rows.append([d, t, subj.code, subj.name, dept.code, sem.number, counts.get(exam.id, 0),
                     ", ".join(sorted(rooms.get(exam.id, []))) or "—"])
    return rows


TT_COLS = ["Date", "Time", "Code", "Subject", "Dept", "Sem", "Students", "Rooms"]


def build(kind, version, params):
    meta = REPORTS[kind]
    rd = ReportData(meta["title"], version)
    if kind == "timetable":
        rd.section(None, TT_COLS, _timetable_rows(version))
    elif kind == "timetable_department":
        dept = db.session.get(Department, params.get("department_id"))
        if not dept:
            raise ValueError("Select a department.")
        rd.filters["Department"] = f"{dept.code} – {dept.name}"
        rd.section(None, TT_COLS, _timetable_rows(version, department_id=dept.id))
    elif kind == "timetable_semester":
        sem = db.session.get(Semester, params.get("semester_id"))
        if not sem:
            raise ValueError("Select a semester.")
        rd.filters["Semester"] = sem.name
        rd.section(None, TT_COLS, _timetable_rows(version, semester_id=sem.id))
    elif kind == "timetable_student":
        st = db.session.get(Student, params.get("student_id"))
        if not st:
            raise ValueError("Select a student.")
        rd.filters.update({"Student": f"{st.usn} – {st.name}", "Department": st.department.code})
        rows = []
        for seat, s, subj, slot, room, dept in seating_service.seat_listing(version.id, "student", student_id=st.id):
            d, t = _slot_txt(slot)
            rows.append([d, t, subj.code, subj.name, room.room_number, seat.seat_label])
        rd.section(None, ["Date", "Time", "Code", "Subject", "Room", "Seat"], rows)
        rd.landscape = False
    elif kind in ("seating_room", "seating_student", "seating_subject", "seating_department"):
        order = {"seating_room": "room", "seating_student": "student", "seating_subject": "subject",
                 "seating_department": "department"}[kind]
        kw = {}
        if params.get("room_id"):
            kw["room_id"] = int(params["room_id"])
            rd.filters["Room"] = db.session.get(Room, kw["room_id"]).room_number
        if params.get("student_id"):
            kw["student_id"] = int(params["student_id"])
            rd.filters["Student"] = db.session.get(Student, kw["student_id"]).usn
        if params.get("subject_id"):
            kw["subject_id"] = int(params["subject_id"])
            rd.filters["Subject"] = db.session.get(Subject, kw["subject_id"]).code
        if params.get("department_id"):
            kw["department_id"] = int(params["department_id"])
            rd.filters["Department"] = db.session.get(Department, kw["department_id"]).code
        listing = seating_service.seat_listing(version.id, order, **kw)
        groups = defaultdict(list)
        for seat, s, subj, slot, room, dept in listing:
            d, t = _slot_txt(slot)
            if order == "room":
                key = f"Room {room.room_number} ({room.building}, floor {room.floor}) — {subj.code} {subj.name} — {d} {t}"
                groups[key].append([seat.seat_label, f"R{seat.row_no}", f"C{seat.col_no}", s.usn, s.name, dept.code,
                                    s.section])
            elif order == "subject":
                key = f"{subj.code} – {subj.name} — {d} {t}"
                groups[key].append([s.usn, s.name, dept.code, room.room_number, f"floor {room.floor}", seat.seat_label])
            elif order == "department":
                key = f"Department {dept.code}"
                groups[key].append([s.usn, s.name, subj.code, d, t, room.room_number, seat.seat_label])
            else:
                key = f"{s.usn} – {s.name} ({dept.code})"
                groups[key].append([subj.code, subj.name, d, t, room.room_number, f"floor {room.floor}",
                                    seat.seat_label])
        cols = {"room": ["Seat", "Row", "Col", "USN", "Name", "Dept", "Sec"],
                "subject": ["USN", "Name", "Dept", "Room", "Floor", "Seat"],
                "department": ["USN", "Name", "Subject", "Date", "Time", "Room", "Seat"],
                "student": ["Code", "Subject", "Date", "Time", "Room", "Floor", "Seat"]}[order]
        for key in groups:
            rd.section(key, cols, groups[key])
        if not groups:
            rd.section(None, cols, [])
    elif kind == "invigilation":
        fid = params.get("faculty_id")
        if fid:
            rd.filters["Faculty"] = db.session.get(Faculty, int(fid)).name
        rows = []
        for d in invigilation_service.duties_for_version(version.id, int(fid) if fid else None):
            a = d.room_allocation
            dd, t = _slot_txt(d.slot)
            rows.append([dd, t, a.exam.subject.code, a.room.room_number, a.room.building, a.allocated_count,
                         d.position_no, f"{d.faculty.faculty_code} – {d.faculty.name}",
                         "Locked" if d.is_locked else ""])
        rd.section(None, ["Date", "Time", "Exam", "Room", "Building", "Students", "Pos", "Faculty", ""], rows)
    elif kind == "workload":
        rows = [[w["faculty"].faculty_code, w["faculty"].name, w["faculty"].department.code,
                 w["faculty"].designation, w["duties"], w["max"], f"{w['pct']}%",
                 "Active" if w["faculty"].is_active else "Inactive"] for w in invigilation_service.workload(version.id)]
        rd.section(None, ["Code", "Name", "Dept", "Designation", "Duties", "Max", "Load", "Status"], rows)
    elif kind == "room_utilization":
        rows = [[u["room"], u["sessions"], u["seated"], u["capacity"], u["usable"], f"{u['utilization']}%",
                 f"{u['usable_utilization']}%"] for u in room_service.utilization(version.id)]
        rd.section(None, ["Room", "Exam sessions", "Seated", "Physical seats", "Usable seats", "Utilisation",
                          "Of usable"], rows)
    elif kind == "clash":
        rep = version.validation or {}
        counts = rep.get("counts", {})
        labels = rep.get("labels", {})
        rd.section("Summary", ["Check bucket", "Violations"],
                   [[labels.get(k, k), v] for k, v in counts.items()] +
                   [["Total violations", rep.get("total_violations", 0)], ["Status", rep.get("status", "—")]])
        rd.section("Checks performed", ["#", "Rule", "Violations"],
                   [[c["no"], c["title"], c["violations"]] for c in rep.get("checks", [])])
        if rep.get("violations"):
            rd.section("Violations", ["Rule", "Detail", "Suggested correction"],
                       [[v["check"], v["message"], v["suggestion"]] for v in rep["violations"]])
        if rep.get("warnings"):
            rd.section("Warnings (explicitly reported)", ["Rule", "Detail"],
                       [[w["check"], w["message"]] for w in rep["warnings"]])
    elif kind == "summary":
        st = version.stats or {}
        s = version.session
        rows = [["Session", s.name], ["Academic year", s.academic_year],
                ["Period", f"{s.start_date:%d %b %Y} – {s.end_date:%d %b %Y}"],
                ["Departments", ", ".join(d.code for d in s.departments)],
                ["Semesters", ", ".join(str(x.number) for x in s.semesters)],
                ["Version", f"v{version.version_no} ({version.status})"],
                ["Strategy", f"{version.strategy_requested} -> {version.strategy_used}"],
                ["Examinations", st.get("exams", "—")], ["Slots used", f"{st.get('slots_used', '—')} of {len(s.slots)}"],
                ["Room allocations", st.get("rooms_allocated", "—")], ["Seats assigned", st.get("seats", "—")],
                ["Invigilation duties", st.get("duties", "—")], ["Room utilisation", f"{st.get('room_utilization', '—')}%"],
                ["Validation", (version.validation or {}).get("status", "—")]]
        rd.section("Overview", ["Item", "Value"], rows)
        rd.section("Timetable", TT_COLS, _timetable_rows(version))
    return rd


# --------------------------------------------------------------------------- renderers
class _NumberedCanvas(rl_canvas.Canvas):
    """Two-pass canvas so every page can print 'Page x of y'."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved = []

    def showPage(self):
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved)
        for state in self._saved:
            self.__dict__.update(state)
            self.setFont("Helvetica", 8)
            self.setFillColor(colors.HexColor("#6b7280"))
            w, _ = self._pagesize
            self.drawRightString(w - 15 * mm, 10 * mm, f"Page {self._pageNumber} of {total}")
            super().showPage()
        super().save()


def _header_footer(rd):
    inst = current_app.config["INSTITUTION_NAME"]
    generated = datetime.now().strftime("%d %b %Y %H:%M")

    def draw(canvas, doc):
        w, h = doc.pagesize
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0, h - 22 * mm, w, 22 * mm, stroke=0, fill=1)
        canvas.setFillColor(TEAL)
        canvas.rect(0, h - 23.2 * mm, w, 1.2 * mm, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 13)
        canvas.drawString(15 * mm, h - 10 * mm, inst)
        canvas.setFont("Helvetica", 9)
        canvas.drawString(15 * mm, h - 16 * mm, f"Examination Cell · {rd.session.name}")
        canvas.setFont("Helvetica-Bold", 10)
        canvas.drawRightString(w - 15 * mm, h - 10 * mm, "ECAS")
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(w - 15 * mm, h - 16 * mm, f"Schedule v{rd.version.version_no} · {rd.version.status}")
        canvas.setFillColor(colors.HexColor("#6b7280"))
        canvas.setFont("Helvetica", 8)
        canvas.drawString(15 * mm, 10 * mm, f"Generated {generated} · ECAS – One System. Every Exam. Zero Clashes.")
        canvas.restoreState()

    return draw


def to_pdf(rd):
    buf = io.BytesIO()
    size = landscape(A4) if rd.landscape else A4
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=30 * mm,
                            bottomMargin=18 * mm, title=rd.title, author="ECAS")
    styles = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=styles["Title"], textColor=NAVY, fontSize=16, spaceAfter=2, alignment=0)
    small = ParagraphStyle("s", parent=styles["Normal"], fontSize=8.5, textColor=colors.HexColor("#4b5563"))
    cell = ParagraphStyle("c", parent=styles["Normal"], fontSize=8, leading=10)
    head = ParagraphStyle("h", parent=styles["Heading3"], textColor=NAVY, fontSize=10.5, spaceBefore=8, spaceAfter=4)
    story = [Paragraph(rd.title, title)]
    filt = [f"<b>Session:</b> {rd.session.name}", f"<b>Academic year:</b> {rd.session.academic_year}"]
    filt += [f"<b>{k}:</b> {v}" for k, v in rd.filters.items()]
    if "Department" not in rd.filters:
        filt.append("<b>Department:</b> All")
    filt.append(f"<b>Generated:</b> {datetime.now():%d %b %Y %H:%M}")
    story += [Paragraph(" &nbsp;·&nbsp; ".join(filt), small), Spacer(1, 6)]
    avail = size[0] - 30 * mm
    for sec in rd.sections:
        block = []
        if sec["heading"]:
            block.append(Paragraph(_esc(sec["heading"]), head))
        if not sec["rows"]:
            block.append(Paragraph("<i>No records.</i>", small))
            story.append(KeepTogether(block))
            continue
        data = [[Paragraph(f"<b>{_esc(c)}</b>", ParagraphStyle("hh", parent=cell, textColor=colors.white))
                 for c in sec["columns"]]]
        data += [[Paragraph(_esc(v), cell) for v in row] for row in sec["rows"]]
        ncol = len(sec["columns"])
        t = Table(data, repeatRows=1, colWidths=[avail / ncol] * ncol if ncol > 8 else None, hAlign="LEFT")
        style = [("BACKGROUND", (0, 0), (-1, 0), NAVY), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                 ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d7dbe8")),
                 ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        for i in range(1, len(data)):
            if i % 2 == 0:
                style.append(("BACKGROUND", (0, i), (-1, i), ZEBRA))
        t.setStyle(TableStyle(style))
        block.append(t)
        # Keep short sections (heading + table) on one page; long tables split with repeated headers.
        story.append(KeepTogether(block) if len(data) <= 25 else block[0])
        if len(data) > 25 and len(block) > 1:
            story.extend(block[1:])
        story.append(Spacer(1, 6))
    draw = _header_footer(rd)
    doc.build(story, onFirstPage=draw, onLaterPages=draw, canvasmaker=_NumberedCanvas)
    return buf.getvalue()


def _esc(v):
    from markupsafe import escape
    return str(escape("" if v is None else v))


def to_xlsx(rd):
    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([current_app.config["INSTITUTION_NAME"]])
    ws["A1"].font = Font(bold=True, size=14, color="1B2559")
    ws.append([rd.title])
    ws["A2"].font = Font(bold=True, size=12)
    ws.append([f"Session: {rd.session.name}", f"Version v{rd.version.version_no} ({rd.version.status})",
               f"Generated: {datetime.now():%d %b %Y %H:%M}"] + [f"{k}: {v}" for k, v in rd.filters.items()])
    ws.append([])
    fill = PatternFill("solid", fgColor="1B2559")
    widths = defaultdict(int)
    for sec in rd.sections:
        if sec["heading"]:
            ws.append([sec["heading"]])
            ws.cell(ws.max_row, 1).font = Font(bold=True, color="0FA3A3")
        ws.append(sec["columns"])
        for i in range(1, len(sec["columns"]) + 1):
            c = ws.cell(ws.max_row, i)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = fill
            c.alignment = Alignment(horizontal="center")
        for row in sec["rows"]:
            ws.append(list(row))
            for i, v in enumerate(row, start=1):
                widths[i] = max(widths[i], min(60, len(str(v))))
        ws.append([])
    for i, w in widths.items():
        ws.column_dimensions[get_column_letter(i)].width = max(10, w + 2)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_csv(rd):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([rd.title, rd.session.name, f"v{rd.version.version_no}", datetime.now().strftime("%Y-%m-%d %H:%M")])
    for sec in rd.sections:
        if sec["heading"]:
            w.writerow([sec["heading"]])
        w.writerow(sec["columns"])
        w.writerows(sec["rows"])
        w.writerow([])
    return buf.getvalue().encode("utf-8-sig")


def render(rd, fmt):
    if fmt == "pdf":
        return to_pdf(rd), "application/pdf"
    if fmt == "xlsx":
        return to_xlsx(rd), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return to_csv(rd), "text/csv"


# --------------------------------------------------------------------------- hall ticket
def hall_ticket_pdf(student, version):
    buf = io.BytesIO()
    rd = ReportData("Examination Hall Ticket", version, landscape_mode=False)
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=32 * mm,
                            bottomMargin=20 * mm, title="Hall Ticket")
    styles = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=styles["Title"], textColor=NAVY, fontSize=18, alignment=TA_CENTER)
    normal = ParagraphStyle("n", parent=styles["Normal"], fontSize=10, leading=14)
    story = [Paragraph("EXAMINATION HALL TICKET", title), Spacer(1, 6)]
    info = [["USN", student.usn, "Department", f"{student.department.code} – {student.department.name}"],
            ["Name", student.name, "Semester / Section", f"{student.semester.number} / {student.section}"],
            ["Session", version.session.name, "Academic year", student.academic_year]]
    t = Table(info, colWidths=[28 * mm, 55 * mm, 35 * mm, 56 * mm])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c8cde0")),
                           ("BACKGROUND", (0, 0), (0, -1), ZEBRA), ("BACKGROUND", (2, 0), (2, -1), ZEBRA),
                           ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"), ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                           ("FONTSIZE", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story += [t, Spacer(1, 12)]
    rows = [["#", "Date", "Time", "Code", "Subject", "Room", "Floor", "Seat"]]
    for i, (seat, s, subj, slot, room, dept) in enumerate(
            seating_service.seat_listing(version.id, "student", student_id=student.id), start=1):
        d, tm = _slot_txt(slot)
        rows.append([i, d, tm, subj.code, Paragraph(_esc(subj.name), normal), room.room_number, room.floor,
                     seat.seat_label])
    t2 = Table(rows, repeatRows=1, colWidths=[8 * mm, 28 * mm, 22 * mm, 18 * mm, 52 * mm, 18 * mm, 12 * mm, 16 * mm])
    t2.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), NAVY), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#d7dbe8")),
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story += [t2, Spacer(1, 14)]
    for line in ["Carry this hall ticket and your institution ID card to every examination.",
                 "Be seated 15 minutes before the start time. Your seat number is printed above.",
                 "Electronic devices are not permitted inside the examination hall."]:
        story.append(Paragraph("• " + line, normal))
    story += [Spacer(1, 30), Paragraph("Controller of Examinations", ParagraphStyle(
        "sig", parent=normal, alignment=2, fontName="Helvetica-Bold"))]
    draw = _header_footer(rd)
    doc.build(story, onFirstPage=draw, onLaterPages=draw, canvasmaker=_NumberedCanvas)
    return buf.getvalue()
