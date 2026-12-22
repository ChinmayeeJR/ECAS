"""Generate a large, realistic, fictional ECAS test dataset.

    python sample_data/generate_test_dataset.py                 # write the import files only
    python sample_data/generate_test_dataset.py --build-db      # also build instance/ecas_test.db from them

The files go to sample_data/test_dataset/. Every person, USN, email and phone number is fictional
(college code 1EC, e-mail domain example.edu, which is reserved for examples).
Output is deterministic: the same files are produced on every run.

--build-db never touches the real database: it creates (or recreates) a separate SQLite file,
adds the departments and semesters (these have no import), then loads every file through the
application's own import service, exactly as the Bulk import page does.
"""
import argparse
import csv
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "test_dataset")

ACADEMIC_YEAR = "2026-27"
STUDENTS_PER_COHORT = 100          # per department per year
SECTIONS = ["A", "B"]              # 50 + 50
FACULTY_PER_DEPT = 18
# odd term: year -> (semester, admission batch used in the USN)
YEARS = {1: (1, "26"), 2: (3, "25"), 3: (5, "24"), 4: (7, "23")}

DEPARTMENTS = [
    ("CS", "Computer Science and Engineering"),
    ("IS", "Information Science and Engineering"),
    ("AI", "Artificial Intelligence and Machine Learning"),
    ("EC", "Electronics and Communication Engineering"),
    ("EE", "Electrical and Electronics Engineering"),
    ("ME", "Mechanical Engineering"),
    ("CV", "Civil Engineering"),
]
SEMESTERS = [(1, "Semester 1"), (3, "Semester 3"), (5, "Semester 5"), (7, "Semester 7")]

# ---------------------------------------------------------------- subjects
# (code suffix, name, type, credits, duration in minutes)
STREAM_SEM1 = {
    "CS": ("Applied Physics for CSE Stream", "Principles of Programming Using C", "Introduction to Electrical Engineering"),
    "EC": ("Applied Physics for EEE Stream", "Basic Electronics", "Introduction to C Programming"),
    "ME": ("Applied Chemistry for ME Stream", "Elements of Mechanical Engineering", "Introduction to C Programming"),
    "CV": ("Applied Chemistry for CV Stream", "Engineering Mechanics", "Introduction to C Programming"),
}
STREAM_OF = {"CS": "CS", "IS": "CS", "AI": "CS", "EC": "EC", "EE": "EC", "ME": "ME", "CV": "CV"}

CORE = {
    "CS": {3: ["Mathematics for Computer Science", "Digital Design and Computer Organization", "Operating Systems",
               "Data Structures and Applications", "Object Oriented Programming with Java"],
           5: ["Software Engineering and Project Management", "Computer Networks", "Theory of Computation",
               "Artificial Intelligence"],
           7: ["Big Data Analytics", "Parallel Computing", "Cryptography and Network Security"],
           "pe": ["Deep Learning", "Blockchain Technology"]},
    "IS": {3: ["Mathematics for Computer Science", "Digital Design and Computer Organization", "Operating Systems",
               "Data Structures and Applications", "Object Oriented Programming with C++"],
           5: ["Software Engineering", "Computer Networks", "Database Management Systems", "Web Technologies"],
           7: ["Information and Network Security", "Cloud Computing", "Software Testing"],
           "pe": ["Natural Language Processing", "Internet of Things"]},
    "AI": {3: ["Probability and Statistics", "Digital Design and Computer Organization", "Operating Systems",
               "Data Structures and Applications", "Python Programming for AI"],
           5: ["Machine Learning", "Computer Networks", "Database Management Systems", "Theory of Computation"],
           7: ["Deep Learning", "Natural Language Processing", "Computer Vision"],
           "pe": ["Reinforcement Learning", "Generative AI"]},
    "EC": {3: ["Mathematics for Electronics", "Network Analysis", "Analog Electronic Circuits", "Digital System Design",
               "Signals and Systems"],
           5: ["Digital Signal Processing", "Communication Theory", "Electromagnetic Waves", "Microcontrollers"],
           7: ["VLSI Design", "Microwave and Antennas", "Computer Networks"],
           "pe": ["Embedded Systems", "Wireless Communication"]},
    "EE": {3: ["Mathematics for Electrical Engineering", "Electric Circuit Analysis", "Analog Electronic Circuits",
               "Transformers and Generators", "Electrical Measurements"],
           5: ["Power Electronics", "Control Systems", "Transmission and Distribution", "Electric Motors"],
           7: ["Power System Analysis", "Power System Protection", "High Voltage Engineering"],
           "pe": ["Electric Vehicles", "Smart Grid Technologies"]},
    "ME": {3: ["Mathematics for Mechanical Engineering", "Mechanics of Materials", "Engineering Thermodynamics",
               "Manufacturing Processes", "Material Science"],
           5: ["Design of Machine Elements", "Fluid Mechanics", "Turbo Machines", "Theory of Machines"],
           7: ["Finite Element Methods", "Heat Transfer", "Control Engineering"],
           "pe": ["Additive Manufacturing", "Automotive Engineering"]},
    "CV": {3: ["Mathematics for Civil Engineering", "Strength of Materials", "Fluid Mechanics and Hydraulics",
               "Surveying", "Building Materials and Construction"],
           5: ["Design of RC Structural Elements", "Geotechnical Engineering", "Highway Engineering",
               "Water Supply Engineering"],
           7: ["Design of Steel Structures", "Estimation and Costing", "Hydrology and Irrigation"],
           "pe": ["Earthquake Engineering", "Pavement Design"]},
}
# Semester-5 open electives, offered by one department and taken by students of OTHER departments.
OPEN_ELECTIVES = [("OE51", "Introduction to Data Science", "CS"), ("OE52", "Sensors and Applications", "EC"),
                  ("OE53", "Renewable Energy Sources", "EE"), ("OE54", "Industrial Safety", "ME"),
                  ("OE55", "Environmental Impact Assessment", "CV")]

# ---------------------------------------------------------------- people
FIRST_M = ["Aarav", "Abhishek", "Aditya", "Akash", "Amith", "Anil", "Arjun", "Basavaraj", "Bharath", "Chandan",
           "Chetan", "Darshan", "Deepak", "Dhanush", "Ganesh", "Girish", "Harsha", "Hemanth", "Karthik", "Kiran",
           "Lohith", "Mahesh", "Manjunath", "Manoj", "Mohan", "Naveen", "Nikhil", "Nithin", "Pavan", "Pradeep",
           "Prajwal", "Pranav", "Prashanth", "Praveen", "Rahul", "Rakesh", "Ravi", "Rohan", "Sachin", "Sagar",
           "Sandeep", "Santosh", "Shashank", "Shivu", "Siddharth", "Srinivas", "Sudeep", "Sumanth", "Suraj", "Tejas",
           "Varun", "Vijay", "Vikram", "Vinay", "Vishal", "Yashas", "Yogesh", "Mohammed", "Imran", "Sameer"]
FIRST_F = ["Aishwarya", "Akshatha", "Amrutha", "Ananya", "Anusha", "Apoorva", "Bhavana", "Bindu", "Chaitra", "Deepa",
           "Divya", "Gagana", "Harshitha", "Kavya", "Keerthi", "Lakshmi", "Meghana", "Navya", "Nayana", "Neha",
           "Nisarga", "Pallavi", "Pooja", "Prarthana", "Pratheeksha", "Priya", "Rachana", "Rakshitha", "Ramya",
           "Sahana", "Sanjana", "Shreya", "Shruthi", "Sindhu", "Sneha", "Spandana", "Swathi", "Tanuja", "Varsha",
           "Vidya", "Yashaswini", "Ayesha", "Fathima", "Sana", "Tejaswini"]
SURNAMES = ["Rao", "Shetty", "Gowda", "Patil", "Hegde", "Kulkarni", "Naik", "Bhat", "Desai", "Joshi", "Kumar",
            "Reddy", "Murthy", "Prasad", "Nayak", "Kamath", "Shenoy", "Pai", "Hiremath", "Angadi", "Hosamani",
            "Kattimani", "Patel", "Iyer", "Nair", "Menon", "Sharma", "Khan", "Sheikh", "Pujar", "Biradar",
            "Chavan", "Jadhav", "Kadam", "Malagi", "Banakar", "Halli", "Gouda", "Hugar", "Talawar"]
INITIALS = list("BCDGHKMNPRSTV")


def student_name(rng):
    first = rng.choice(FIRST_M if rng.random() < 0.55 else FIRST_F)
    style = rng.random()
    if style < 0.45:
        return f"{first} {rng.choice(INITIALS)} {rng.choice(INITIALS)}"     # e.g. "Darshan K M" (common locally)
    if style < 0.6:
        return f"{first} {rng.choice(INITIALS)}"
    return f"{first} {rng.choice(SURNAMES)}"


def faculty_name(rng, designation):
    first = rng.choice(FIRST_M if rng.random() < 0.55 else FIRST_F)
    title = "Dr." if designation != "Assistant Professor" or rng.random() < 0.3 else "Prof."
    return f"{title} {first} {rng.choice(SURNAMES)}"


def phone(rng, used):
    while True:
        p = rng.choice("6789") + "".join(rng.choice("0123456789") for _ in range(9))
        if p not in used:
            used.add(p)
            return p


def slug(name):
    return "".join(c for c in name.lower().replace(" ", ".") if c.isalnum() or c == ".").strip(".")


# ---------------------------------------------------------------- build rows
def build():
    rng = random.Random(20261215)
    phones = set()

    subjects = []          # code, name, dept, sem, credits, duration, type
    cohort_subjects = {}   # (dept, sem) -> list of codes every student takes
    pe_choices = {}        # dept -> [code, code]
    for dept, _ in DEPARTMENTS:
        st = STREAM_SEM1[STREAM_OF[dept]]
        sem1 = [("11", "Engineering Mathematics I", "THEORY", 4, 180), ("12", st[0], "THEORY", 4, 180),
                ("13", st[1], "THEORY", 3, 180), ("14", st[2], "THEORY", 3, 180),
                ("15", "Communicative English", "THEORY", 1, 120)]
        for suf, name, typ, cr, dur in sem1:
            subjects.append([dept + suf, name, dept, 1, cr, dur, typ])
        cohort_subjects[(dept, 1)] = [dept + s[0] for s in sem1]
        for sem in (3, 5, 7):
            codes = []
            for i, name in enumerate(CORE[dept][sem], start=1):
                code = f"{dept}{sem}{i}"
                subjects.append([code, name, dept, sem, 4 if i <= 3 else 3, 180, "THEORY"])
                codes.append(code)
            cohort_subjects[(dept, sem)] = codes
        pe = []
        for j, name in enumerate(CORE[dept]["pe"], start=4):
            code = f"{dept}7{j}"
            subjects.append([code, name, dept, 7, 3, 180, "ELECTIVE"])
            pe.append(code)
        pe_choices[dept] = pe
    for code, name, dept in OPEN_ELECTIVES:
        subjects.append([code, name, dept, 5, 3, 180, "ELECTIVE"])

    students, registrations = [], []
    used_emails = set()
    for dept, _ in DEPARTMENTS:
        oe_pool = [oe[0] for oe in OPEN_ELECTIVES if oe[2] != dept]
        for year, (sem, batch) in YEARS.items():
            for n in range(1, STUDENTS_PER_COHORT + 1):
                usn = f"1EC{batch}{dept}{n:03d}"
                name = student_name(rng)
                local = f"{slug(name.split()[0])}.{usn.lower()}"
                email = f"{local}@example.edu"
                assert email not in used_emails
                used_emails.add(email)
                section = SECTIONS[(n - 1) * len(SECTIONS) // STUDENTS_PER_COHORT]
                students.append([usn, name, email, phone(rng, phones), dept, sem, section, ACADEMIC_YEAR, "ACTIVE"])
                codes = list(cohort_subjects[(dept, sem)])
                if sem == 5:
                    codes.append(oe_pool[(n - 1) % len(oe_pool)])          # spread evenly over the open electives
                if sem == 7:
                    codes.append(pe_choices[dept][rng.random() < 0.5])     # pick one professional elective
                registrations += [[usn, c] for c in codes]

    # faculty: 2 professors, 4 associate, 12 assistant per department; every subject gets a teacher
    faculty = []
    by_dept = {d: [s[0] for s in subjects if s[2] == d] for d, _ in DEPARTMENTS}
    for dept, _ in DEPARTMENTS:
        designations = ["Professor"] * 2 + ["Associate Professor"] * 4 + \
                       ["Assistant Professor"] * (FACULTY_PER_DEPT - 6)
        max_duties = {"Professor": 4, "Associate Professor": 6, "Assistant Professor": 8}
        teach = {i: [] for i in range(FACULTY_PER_DEPT)}
        for k, code in enumerate(by_dept[dept]):
            teach[k % FACULTY_PER_DEPT].append(code)
        # second teacher for the large first-year and second-year courses
        extra = [c for c in by_dept[dept] if c[2] in "13"]
        for k, code in enumerate(extra):
            idx = (len(by_dept[dept]) + k) % FACULTY_PER_DEPT
            if code not in teach[idx]:
                teach[idx].append(code)
        for i in range(FACULTY_PER_DEPT):
            des = designations[i]
            fname = faculty_name(rng, des)
            fcode = f"{dept}F{i + 1:02d}"
            faculty.append([fcode, fname, f"{slug(fname.split()[1])}.{fcode.lower()}@example.edu", phone(rng, phones),
                            dept, des, max_duties[des], ";".join(teach[i])])

    rooms = []
    for b, building, count, cap, r, c, typ in [
        ("A", "Main Block", 12, 60, 6, 10, "CLASSROOM"),
        ("B", "Science Block", 12, 48, 6, 8, "CLASSROOM"),
        ("C", "Technology Block", 10, 40, 5, 8, "CLASSROOM"),
        ("D", "Mechanical Block", 6, 60, 6, 10, "CLASSROOM"),
    ]:
        for i in range(count):
            floor = 1 + i // 4
            rooms.append([f"{b}-{floor}{(i % 4) + 1:02d}", building, floor, typ, cap, r, c])
    rooms += [["SH-1", "Seminar Block", 0, "SEMINAR", 90, 9, 10], ["SH-2", "Seminar Block", 0, "SEMINAR", 90, 9, 10],
              ["EH-1", "Examination Hall", 0, "HALL", 150, 10, 15], ["EH-2", "Examination Hall", 0, "HALL", 150, 10, 15]]
    return subjects, students, registrations, faculty, rooms


HEADERS = {
    "subjects": ["code", "name", "department_code", "semester", "credits", "exam_duration_min", "subject_type"],
    "students": ["usn", "name", "email", "phone", "department_code", "semester", "section", "academic_year", "status"],
    "faculty": ["faculty_code", "name", "email", "phone", "department_code", "designation", "max_duties", "subjects"],
    "registrations": ["usn", "subject_code"],
    "rooms": ["room_number", "building", "floor", "room_type", "capacity", "num_rows", "num_cols"],
}
ORDER = ["subjects", "students", "faculty", "registrations", "rooms"]


def write_files(data):
    os.makedirs(OUT, exist_ok=True)
    for i, key in enumerate(ORDER, start=1):
        path = os.path.join(OUT, f"{i}_{key}.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(HEADERS[key])
            w.writerows(data[key])
    with open(os.path.join(OUT, "0_departments_and_semesters.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["kind", "code_or_number", "name"])
        w.writerows([["department", c, n] for c, n in DEPARTMENTS] + [["semester", n, name] for n, name in SEMESTERS])


def build_db(db_path):
    if os.path.exists(db_path):
        os.remove(db_path)
    os.environ["DATABASE_URL"] = "sqlite:///" + db_path.replace("\\", "/")
    sys.path.insert(0, PROJECT)
    from app import create_app
    from app.extensions import db
    from app.models import Department, Semester
    from app.seed import create_admin
    from app.services import import_service as imp
    from config import Config

    class BuildConfig(Config):
        SQLALCHEMY_DATABASE_URI = os.environ["DATABASE_URL"]

    app = create_app(BuildConfig)
    with app.app_context():
        db.create_all()
        create_admin()
        for code, name in DEPARTMENTS:
            db.session.add(Department(code=code, name=name))
        for number, name in SEMESTERS:
            db.session.add(Semester(number=number, name=name))
        db.session.commit()
        for i, key in enumerate(ORDER, start=1):
            fname = f"{i}_{key}.csv"
            with open(os.path.join(OUT, fname), "rb") as f:
                header, records = imp.parse_upload(fname, f.read())
            res = imp.commit_import(key, header, records, mode="all_or_nothing")
            print(f"  {fname:22s} {res['message']}")
            if not res["ok"]:
                for e in res["errors"][:5]:
                    print("     line", e["line"], e["errors"])
                raise SystemExit("Import failed; database left incomplete.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build-db", nargs="?", const=os.path.join(PROJECT, "instance", "ecas_test.db"),
                    metavar="PATH", help="also build a separate SQLite test database (default instance/ecas_test.db)")
    args = ap.parse_args()
    subjects, students, registrations, faculty, rooms = build()
    data = dict(subjects=subjects, students=students, registrations=registrations, faculty=faculty, rooms=rooms)
    write_files(data)
    print(f"Wrote {OUT}")
    for k in ORDER:
        print(f"  {k:14s} {len(data[k]):5d} rows")
    if args.build_db:
        target = os.path.abspath(args.build_db)
        if os.path.basename(target).lower() == "ecas.db":
            raise SystemExit("Refusing to overwrite the main database (ecas.db). Choose another file name.")
        print(f"Building {target}")
        build_db(target)
        print("Done. Admin login: admin / Admin@123")


if __name__ == "__main__":
    main()
