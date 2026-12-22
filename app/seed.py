"""Deterministic, realistic demonstration data (random.Random(2026))."""
import random
from datetime import date, time, timedelta

from werkzeug.security import generate_password_hash

from .extensions import db
from .models import (
    Announcement, Department, Examination, ExamSession, ExamSlot, Faculty, FacultyAvailability, Registration, Role, Room,
    Semester, Student, Subject, User,
)

FIRST = ["Aarav", "Ananya", "Rohan", "Diya", "Karthik", "Meera", "Vivaan", "Isha", "Arjun", "Sneha", "Rahul", "Pooja",
         "Nikhil", "Kavya", "Siddharth", "Riya", "Aditya", "Nandini", "Varun", "Shreya", "Pranav", "Lakshmi", "Harsha",
         "Tanvi", "Manoj", "Divya", "Akash", "Bhavana", "Suraj", "Keerthi", "Yash", "Aishwarya", "Gautham", "Neha",
         "Abhishek", "Sanjana", "Vikram", "Prerana", "Chirag", "Swathi"]
LAST = ["Rao", "Shetty", "Kumar", "Nair", "Hegde", "Iyer", "Reddy", "Sharma", "Patil", "Gowda", "Menon", "Bhat",
        "Kulkarni", "Pai", "Naik", "Joshi", "Murthy", "Prasad", "Desai", "Kamath"]

DEPTS = [("CSE", "Computer Science & Engineering", "CS"), ("ECE", "Electronics & Communication Engineering", "EC"),
         ("ME", "Mechanical Engineering", "ME"), ("ISE", "Information Science & Engineering", "IS")]

CORE = {
    ("CSE", 3): [("CS31", "Data Structures and Applications"), ("CS32", "Digital Design & Computer Organisation")],
    ("CSE", 5): [("CS51", "Database Management Systems"), ("CS52", "Computer Networks")],
    ("CSE", 7): [("CS71", "Cloud Computing"), ("CS72", "Machine Learning")],
    ("ECE", 3): [("EC31", "Network Analysis"), ("EC32", "Analog Electronic Circuits")],
    ("ECE", 5): [("EC51", "Digital Signal Processing"), ("EC52", "Communication Theory")],
    ("ECE", 7): [("EC71", "VLSI Design"), ("EC72", "Microwave & Antennas")],
    ("ME", 3): [("ME31", "Engineering Thermodynamics"), ("ME32", "Mechanics of Materials")],
    ("ME", 5): [("ME51", "Design of Machine Elements"), ("ME52", "Fluid Mechanics")],
    ("ME", 7): [("ME71", "Finite Element Methods"), ("ME72", "Control Engineering")],
    ("ISE", 3): [("IS31", "Object Oriented Programming with Java"), ("IS32", "Discrete Mathematics")],
    ("ISE", 5): [("IS51", "Software Engineering"), ("IS52", "Theory of Computation")],
    ("ISE", 7): [("IS71", "Big Data Analytics"), ("IS72", "Cryptography & Network Security")],
}
COMMON = [("MA301", "Engineering Mathematics III", "CSE", 3, "THEORY", 180),
          ("OE501", "Artificial Intelligence Fundamentals", "CSE", 5, "ELECTIVE", 120),
          ("OE502", "Internet of Things Systems", "ECE", 5, "ELECTIVE", 120),
          ("OE701", "Project Management & Entrepreneurship", "ME", 7, "ELECTIVE", 180)]

ROOMS = [("A-101", "Main Block", 1, "HALL", 120, 10, 12), ("A-102", "Main Block", 1, "CLASSROOM", 60, 6, 10),
         ("A-201", "Main Block", 2, "CLASSROOM", 60, 6, 10), ("A-202", "Main Block", 2, "CLASSROOM", 48, 6, 8),
         ("B-101", "Tech Block", 1, "CLASSROOM", 40, 5, 8), ("B-102", "Tech Block", 1, "CLASSROOM", 40, 5, 8),
         ("B-201", "Tech Block", 2, "CLASSROOM", 36, 6, 6), ("B-202", "Tech Block", 2, "CLASSROOM", 30, 5, 6),
         ("C-101", "Science Block", 1, "SEMINAR", 24, 4, 6), ("C-102", "Science Block", 1, "LAB", 30, 5, 6),
         ("C-201", "Science Block", 2, "CLASSROOM", 30, 5, 6)]

DESIGNATIONS = ["Professor", "Associate Professor", "Assistant Professor", "Assistant Professor"]


def ensure_roles():
    for name, desc in (("admin", "Examination cell administrator"), ("faculty", "Faculty member"),
                       ("student", "Student")):
        if not Role.query.filter_by(name=name).first():
            db.session.add(Role(name=name, description=desc))
    db.session.flush()


def create_admin(username="admin", password="Admin@123", name="Exam Cell Administrator"):
    ensure_roles()
    role = Role.query.filter_by(name="admin").one()
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, full_name=name, email="examcell@ecas.edu", role_id=role.id)
        db.session.add(user)
    user.set_password(password)
    return user


def seed_demo(with_schedule=True, verbose=print):
    rng = random.Random(2026)
    ensure_roles()
    admin = create_admin()
    roles = {r.name: r for r in Role.query.all()}

    sems = {}
    for n in range(1, 9):
        sems[n] = Semester(number=n, name=f"Semester {n}")
        db.session.add(sems[n])
    depts = {}
    for code, name, _ in DEPTS:
        depts[code] = Department(code=code, name=name)
        db.session.add(depts[code])
    db.session.flush()

    subjects = {}
    for (dept, sem), items in CORE.items():
        for code, name in items:
            subjects[code] = Subject(code=code, name=name, department_id=depts[dept].id, semester_id=sems[sem].id,
                                     credits=4, exam_duration_min=180, subject_type="THEORY")
    for code, name, dept, sem, typ, dur in COMMON:
        subjects[code] = Subject(code=code, name=name, department_id=depts[dept].id, semester_id=sems[sem].id,
                                 credits=3, exam_duration_min=dur, subject_type=typ)
    db.session.add_all(subjects.values())

    for num, bld, floor, typ, cap, rows, cols in ROOMS:
        db.session.add(Room(room_number=num, building=bld, floor=floor, room_type=typ, capacity=cap, num_rows=rows,
                            num_cols=cols, is_available=(num != "C-102")))
    db.session.flush()

    # Students: 4 departments x semesters 3/5/7 x 15 students, sections A/B.
    student_pw = generate_password_hash("Student@123")
    students = []
    year_code = {3: "25", 5: "24", 7: "23"}
    used_names = set()
    for code, _, short in DEPTS:
        for sem in (3, 5, 7):
            for i in range(1, 16):
                while True:
                    name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
                    if name not in used_names:
                        used_names.add(name)
                        break
                usn = f"1EC{year_code[sem]}{short}{i:03d}"
                st = Student(usn=usn, name=name, email=f"{usn.lower()}@students.ecas.edu",
                             phone=f"9{rng.randrange(10**8, 10**9)}", department_id=depts[code].id,
                             semester_id=sems[sem].id, section="A" if i <= 8 else "B", academic_year="2026-27",
                             status="ACTIVE")
                students.append((st, code, sem))
                db.session.add(st)
    # one inactive student (excluded from seating, reported by validation as info)
    students[-1][0].status = "INACTIVE"
    db.session.flush()
    db.session.add_all([User(username=st.usn, email=st.email, full_name=st.name, password_hash=student_pw,
                             role_id=roles["student"].id, student_id=st.id) for st, _, _ in students])

    # Registrations: core subjects + common/elective + a few backlog (cross-semester) papers.
    regs = []
    for st, dept, sem in students:
        for code, _ in CORE[(dept, sem)]:
            regs.append((st.id, subjects[code].id))
        if sem == 3:
            regs.append((st.id, subjects["MA301"].id))
        elif sem == 5:
            regs.append((st.id, subjects["OE501" if dept in ("CSE", "ISE", "ME") and rng.random() < 0.6 else "OE502"].id))
        else:
            regs.append((st.id, subjects["OE701"].id))
    sem5 = [s for s in students if s[2] == 5]
    for st, dept, _ in rng.sample(sem5, 6):
        regs.append((st.id, subjects[CORE[(dept, 3)][0][0]].id))  # backlog paper from semester 3
    db.session.execute(db.insert(Registration), [{"student_id": a, "subject_id": b} for a, b in sorted(set(regs))])

    # Faculty: 22 across departments, each teaching 1-2 subjects of their department.
    faculty_pw = generate_password_hash("Faculty@123")
    faculty = []
    per_dept = {"CSE": 6, "ECE": 6, "ME": 5, "ISE": 5}
    for code, _, short in DEPTS:
        dept_subjects = [subjects[c] for (d, _s), items in CORE.items() if d == code for c, _ in items]
        dept_subjects += [subjects[c[0]] for c in COMMON if c[2] == code]
        for i in range(1, per_dept[code] + 1):
            name = f"{'Dr. ' if i <= 2 else 'Prof. '}{rng.choice(FIRST)} {rng.choice(LAST)}"
            f = Faculty(faculty_code=f"{short}F{i:02d}", name=name, email=f"{short.lower()}f{i:02d}@ecas.edu",
                        phone=f"8{rng.randrange(10**8, 10**9)}", department_id=depts[code].id,
                        designation=DESIGNATIONS[min(i - 1, 3)], max_duties=rng.choice([4, 4, 5, 5, 6]))
            f.subjects = rng.sample(dept_subjects, 2 if i % 2 else 1)
            faculty.append(f)
            db.session.add(f)
    faculty[-1].is_active = False  # one faculty on leave
    db.session.flush()
    db.session.add_all([User(username=f.faculty_code, email=f.email, full_name=f.name, password_hash=faculty_pw,
                             role_id=roles["faculty"].id, faculty_id=f.id) for f in faculty])

    # ---- Session 1: semester-end examination (6 days x 2 slots) ---------------------------------
    start = date(2027, 1, 11)
    s1 = ExamSession(name="Semester End Examination – January 2027", session_type="SEMESTER_END",
                     academic_year="2026-27", start_date=start, end_date=start + timedelta(days=6), strategy="spread",
                     max_exams_per_day=1, own_subject_policy="disallow", created_by_id=admin.id,
                     description="Odd semester end examinations for semesters 3, 5 and 7.")
    s1.departments = list(depts.values())
    s1.semesters = [sems[3], sems[5], sems[7]]
    db.session.add(s1)
    db.session.flush()
    day, s1_slots = start, []
    while len(s1_slots) < 12:
        if day.weekday() != 6:  # no Sunday exams
            s1_slots.append(ExamSlot(session_id=s1.id, exam_date=day, start_time=time(9, 30), end_time=time(12, 30),
                                     label="FN"))
            s1_slots.append(ExamSlot(session_id=s1.id, exam_date=day, start_time=time(14, 0), end_time=time(17, 0),
                                     label="AN"))
        day += timedelta(days=1)
    db.session.add_all(s1_slots)
    db.session.flush()
    s1.end_date = max(s.exam_date for s in s1_slots)
    for subj in subjects.values():
        db.session.add(Examination(session_id=s1.id, subject_id=subj.id, duration_min=subj.exam_duration_min))
    # Faculty availability variations: ~12% unavailable.
    for f in faculty:
        for slot in s1_slots:
            if rng.random() < 0.12:
                db.session.add(FacultyAvailability(faculty_id=f.id, slot_id=slot.id, is_available=False,
                                                   reason=rng.choice(["Academic conference", "Lab evaluation",
                                                                      "Medical leave", "Project review"])))

    # ---- Session 2: internal assessment, left in DRAFT for a live demonstration -----------------
    s2_start = date(2027, 2, 15)
    s2 = ExamSession(name="Internal Assessment 2 – February 2027", session_type="INTERNAL", academic_year="2026-27",
                     start_date=s2_start, end_date=s2_start + timedelta(days=4), strategy="compact",
                     max_exams_per_day=2, own_subject_policy="allow", created_by_id=admin.id,
                     description="Second internal assessment for semesters 5 and 7 (live generation demo).")
    s2.departments = list(depts.values())
    s2.semesters = [sems[5], sems[7]]
    s2.invigilator_rules = [[40, 1], [80, 2], [120, 3]]
    s2.seating_policy = {"same_subject_gap": 1, "stagger_rows": False, "separate_branch": True,
                         "distribute_branches": True, "enforcement": "best_effort"}
    db.session.add(s2)
    db.session.flush()
    for k in range(5):
        d = s2_start + timedelta(days=k)
        db.session.add(ExamSlot(session_id=s2.id, exam_date=d, start_time=time(10, 0), end_time=time(12, 0), label="FN"))
        db.session.add(ExamSlot(session_id=s2.id, exam_date=d, start_time=time(14, 0), end_time=time(16, 0), label="AN"))
    for subj in subjects.values():
        if subj.semester_id in (sems[5].id, sems[7].id):
            db.session.add(Examination(session_id=s2.id, subject_id=subj.id, duration_min=min(120, subj.exam_duration_min)))

    # ---- Session 3: deliberately conflicting constraints (clash-detection demo) -----------------
    s3_start = date(2027, 3, 8)
    s3 = ExamSession(name="Supplementary Examination – Conflict Demo", session_type="SUPPLEMENTARY",
                     academic_year="2026-27", start_date=s3_start, end_date=s3_start, strategy="spread",
                     max_exams_per_day=0, own_subject_policy="disallow", created_by_id=admin.id,
                     description="Deliberately infeasible: two slots for exams that pairwise share students, and two "
                                 "conflicting exams locked into the same slot. ECAS must detect and refuse.")
    s3.departments = [depts["CSE"]]
    s3.semesters = [sems[3]]
    db.session.add(s3)
    db.session.flush()
    fn = ExamSlot(session_id=s3.id, exam_date=s3_start, start_time=time(9, 30), end_time=time(12, 30), label="FN")
    an = ExamSlot(session_id=s3.id, exam_date=s3_start, start_time=time(14, 0), end_time=time(16, 0), label="AN")
    db.session.add_all([fn, an])
    db.session.flush()
    for code in ("CS31", "CS32", "MA301"):
        subj = subjects[code]
        db.session.add(Examination(session_id=s3.id, subject_id=subj.id, duration_min=subj.exam_duration_min,
                                   is_locked=code in ("CS31", "CS32"), locked_slot_id=fn.id if code != "MA301" else None))

    db.session.add(Announcement(title="Semester end examinations begin 11 January 2027",
                                body="The draft timetable is being finalised by the examination cell. Students must "
                                     "carry their hall ticket and ID card to every examination.", audience="all",
                                session_id=s1.id, created_by_id=admin.id))
    db.session.add(Announcement(title="Invigilation briefing on 8 January 2027",
                                body="All invigilators must attend the briefing in the A-101 hall at 3:30 PM.",
                                audience="faculty", session_id=s1.id, created_by_id=admin.id))
    db.session.commit()
    verbose(f"Seeded {len(students)} students, {len(faculty)} faculty, {len(subjects)} subjects, {len(ROOMS)} rooms, "
            "3 examination sessions.")

    if with_schedule:
        from .services import timetable_service, workflow_service
        out = timetable_service.generate(s1, user=admin)
        verbose(out.message)
        if out.success:
            verbose(workflow_service.approve(out.version, admin).message)
            verbose(workflow_service.publish(db.session.get(type(out.version), out.version.id), admin).message)
    return admin
