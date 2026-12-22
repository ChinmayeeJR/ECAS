# Sample import files

Use these on **Admin → Bulk Import** after running `flask --app run seed-demo`.

| File | Entity | Expected result |
|---|---|---|
| `students_valid.csv` | Students | 5 valid rows, imported in one transaction (login = USN, password `Welcome@123`) |
| `registrations.csv` | Registrations | Valid once `students_valid.csv` has been imported (otherwise "unknown USN" errors) |
| `students_with_errors.csv` | Students | 1 valid row + 6 row-level errors: duplicate USN in file, unknown department, semester out of range, invalid email, missing USN, USN already in database. *All-or-nothing* rolls the whole file back; *skip invalid* inserts only the valid row. |
| `faculty.csv` | Faculty | 2 faculty with subject mappings (`;`-separated) |
| `rooms.csv` | Rooms | 3 rooms; capacity must not exceed rows × columns |

Blank templates (CSV and Excel) can be downloaded from the import page.

## Full-scale test dataset

`test_dataset/` holds a fictional college-scale dataset: 7 departments x 4 years x 100 students (2,800), 126 faculty, 138 subjects, 13,300 registrations and 44 rooms. It also comes as a ready-made separate database, `instance/ecas_test.db`. See [test_dataset/README.md](test_dataset/README.md); regenerate with `.venv\Scripts\python sample_data\generate_test_dataset.py --build-db`.
