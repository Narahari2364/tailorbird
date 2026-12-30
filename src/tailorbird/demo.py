"""Demo data for the review app: python -m tailorbird.review_app --demo

Builds data/demo/demo.db from demo/jobs.json (all made-up companies) with placeholder resume PDFs, dated
relative to today so the day grouping, "Today: X of 30 ready" and History all have something to show.
Never touches your real database.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from tailorbird.config import DATA_DIR, PROJECT_ROOT
from tailorbird.db import init_db
from tailorbird import targets

DEMO_JSON = PROJECT_ROOT / "demo" / "jobs.json"
DEMO_DIR = DATA_DIR / "demo"


def _pdf(text: str) -> bytes:
    """A one-page placeholder PDF with a single line of text."""
    stream = f"BT /F1 14 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> "
            b"/Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def build(today: date | None = None) -> Path:
    today = today or targets.today()
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    (DEMO_DIR / "resumes").mkdir(exist_ok=True)
    db = DEMO_DIR / "demo.db"
    db.unlink(missing_ok=True)
    conn = init_db(db)
    jobs = json.loads(DEMO_JSON.read_text())["jobs"]
    for i, j in enumerate(jobs, 1):
        day = lambda off: (today + timedelta(days=off)).isoformat() if off is not None else None  # noqa: E731
        added = datetime.combine(today + timedelta(days=j["added"]), datetime.min.time()) + timedelta(hours=9, minutes=i)
        status = "applied" if j.get("applied") is not None else ("skipped" if j.get("skipped") else "tailored")
        matched = round(j["match"] * j["keywords"] / 100)
        conn.execute(
            "INSERT INTO jobs (id, source, external_id, company, title, url, ats, location, posted_date, deadline, "
            "description, eligibility_status, eligibility_reason, review_flags, match_can_defend, match_learning, "
            "match_projected, keyword_count, true_gaps, structured_json, status, skip_reason, skipped_at, match_tier, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, 'other', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (i, j["source"], f"demo-{i:04d}", j["company"], j["title"], f"https://example.com/jobs/demo-{i:04d}",
             j["location"], day(j["posted"]), day(j["deadline"]), "Sample posting text (demo data).",
             "review" if j.get("review") else "eligible", j.get("review"),
             json.dumps([f"Eligibility: {j['review']}"]) if j.get("review") else None,
             j["match"], j["match"], j["keywords"], json.dumps(j["gaps"]),
             json.dumps({"work_term": j["term"], "job_type": "Internship", "matched": matched}),
             status, j.get("skipped"), added.isoformat(timespec="seconds") if j.get("skipped") else None,
             j.get("tier"), (added + timedelta(hours=5)).strftime("%Y-%m-%d %H:%M:%S")))
        pdf = DEMO_DIR / "resumes" / f"Jordan_Lee_{j['title'].split(' (')[0].replace(' ', '_').replace(',', '')}_" \
                                     f"{j['company'].replace(' ', '_')}_demo{i:02d}.pdf"
        pdf.write_bytes(_pdf(f"Sample tailored resume for {j['company']} (demo data)"))
        applied_at = (added + timedelta(days=j["applied"] - j["added"], hours=3)).isoformat(timespec="seconds") \
            if j.get("applied") is not None else None
        conn.execute("INSERT INTO applications (job_id, resume_path, status, applied_at, notes) VALUES (?, ?, ?, ?, ?)",
                     (i, str(pdf), "applied" if applied_at else "tailored", applied_at,
                      json.dumps({"tailored_at": added.isoformat(timespec="seconds"), "converter": "demo"})))
    conn.commit()
    conn.close()
    return db


if __name__ == "__main__":
    print(f"Demo database: {build()}")
