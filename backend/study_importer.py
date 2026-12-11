"""Non-destructive read-only study.db inspector, importer, and CBSE curriculum seeder."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import DB_PATH
from .database import KyrosDatabase, now_iso

# Standard CBSE Class 6-12 syllabus aligned with KYROS Liquid Glass study view.
SEED_SYLLABUS: Dict[str, List[Dict[str, Any]]] = {
    "10": [
        {
            "name": "Mathematics (Basic)",
            "icon": "∑",
            "meta": "80 marks · 15 chapters",
            "chapters": [
                ("Real Numbers", 1, "Euclid's division lemma, HCF–LCM via prime factorisation, irrationality proofs (√2, √3)."),
                ("Polynomials", 1, "Degree, zeroes & coefficients, relationship between zeroes and coefficients."),
                ("Pair of Linear Equations in Two Variables", 1, "Graphical & algebraic methods, consistency conditions, word problems."),
                ("Quadratic Equations", 1, "Factorisation, discriminant & nature of roots, quadratic formula."),
                ("Arithmetic Progressions", 0, "nth term of AP, sum of first n terms, word problems."),
                ("Triangles", 1, "Similarity criteria (AAA, SSS, SAS), Basic Proportionality Theorem."),
                ("Coordinate Geometry", 0, "Distance formula, section formula, area of a triangle."),
                ("Introduction to Trigonometry", 1, "Trigonometric ratios, standard values, identities (sin²θ+cos²θ=1)."),
                ("Some Applications of Trigonometry", 0, "Line of sight, angle of elevation & depression, heights & distances."),
                ("Circles", 1, "Tangent properties, length of tangent from external point, proof questions."),
                ("Constructions", 0, "Division of line segment, tangents to a circle."),
                ("Areas Related to Circles", 0, "Area & perimeter of sectors and segments."),
                ("Surface Areas and Volumes", 1, "Cylinder, cone, sphere, hemisphere — surface area & volume."),
                ("Statistics", 0, "Mean, median & mode of grouped data."),
                ("Probability", 0, "Classical probability, simple events, card & dice problems."),
            ],
        },
        {
            "name": "Science",
            "icon": "⚗",
            "meta": "80 marks · Physics · Chemistry · Biology",
            "chapters": [
                ("Light — Reflection and Refraction", 1, "Mirror formula, magnification, refractive index, lens formula, power."),
                ("Human Eye and the Colourful World", 1, "Defects of vision & correction, dispersion, scattering."),
                ("Electricity", 1, "Ohm's law, series & parallel circuits, heating effect, electric power."),
                ("Magnetic Effects of Electric Current", 1, "Magnetic field, force on conductor, domestic circuits."),
                ("Chemical Reactions and Equations", 1, "Balancing equations, types of reactions, redox, corrosion & rancidity."),
                ("Acids, Bases and Salts", 1, "pH scale, salts & uses, washing soda, baking soda, plaster of Paris."),
                ("Metals and Non-metals", 1, "Reactivity series, ionic compounds, extraction, corrosion prevention."),
                ("Carbon and its Compounds", 1, "Covalent bonding, homologous series, ethanol, ethanoic acid, soaps."),
                ("Life Processes", 1, "Nutrition, respiration, transportation & excretion in plants and humans."),
                ("Control and Coordination", 1, "Nervous system, reflex arc, endocrine hormones, plant hormones."),
                ("How do Organisms Reproduce?", 0, "Asexual & sexual reproduction, contraception methods."),
                ("Heredity", 1, "Mendel's experiments, sex determination, inherited traits."),
                ("Our Environment", 0, "Food chains & webs, ozone depletion, waste management."),
            ],
        },
        {
            "name": "Social Science",
            "icon": "◎",
            "meta": "80 marks · History · Geography · Civics · Economics",
            "chapters": [
                ("The Rise of Nationalism in Europe", 1, "French Revolution legacy, unification of Germany & Italy."),
                ("Nationalism in India", 1, "Non-Cooperation & Civil Disobedience, Salt March."),
                ("Resources and Development", 0, "Types of resources, soil classification, conservation."),
                ("Agriculture", 1, "Cropping seasons, major crops, food security."),
                ("Minerals and Energy Resources", 0, "Distribution of minerals, conventional & non-conventional energy."),
                ("Manufacturing Industries", 0, "Agro-based & mineral-based industries, industrial pollution."),
                ("Power Sharing", 1, "Horizontal & vertical distribution, Belgium & Sri Lanka."),
                ("Federalism", 0, "Union/State/Concurrent lists, Panchayati Raj."),
                ("Political Parties", 0, "Functions, national & regional parties, reforms."),
                ("Outcomes of Democracy", 1, "Accountable, responsive & legitimate government."),
                ("Sectors of the Indian Economy", 1, "Primary/secondary/tertiary, organised vs unorganised."),
                ("Money and Credit", 1, "Role of banks, self-help groups, formal vs informal credit."),
                ("Globalisation and the Indian Economy", 1, "MNCs, liberalisation, WTO impact."),
            ],
        },
        {
            "name": "English",
            "icon": "Aa",
            "meta": "80 marks · Literature + Language",
            "chapters": [
                ("A Letter to God", 0, "Theme of faith & irony; Lencho character sketch."),
                ("Nelson Mandela: Long Walk to Freedom", 1, "Apartheid, courage & freedom extract QA."),
                ("From the Diary of Anne Frank", 0, "Diary entries & character comprehension."),
                ("The Thief's Story", 1, "Trust, manipulation & reform — Hari Singh and Anil."),
                ("The Sermon at Benares", 1, "Buddha's teaching on suffering & impermanence."),
                ("Grammar & Writing", 1, "Tenses, modals, reported speech, formal letter & analytical paragraph."),
            ],
        },
        {
            "name": "Hindi",
            "icon": "अ",
            "meta": "80 marks · साहित्य + व्याकरण",
            "chapters": [
                ("पद — सूरदास और तुलसीदास", 1, "सूर के पदों का भावार्थ, भक्ति, कठिन शब्दार्थ।"),
                ("बड़े भाई साहब — प्रेमचन्द", 1, "भाई-बहन के रिश्ते व अनुभव बनाम किताबी ज्ञान।"),
                ("तीसरी कसम के शिल्पकार शैलेंद्र", 1, "शैलेंद्र का जीवन-परिचय व संवेदनशील कला।"),
                ("संचयन — हरिहर काका", 1, "संयुक्त परिवार का यथार्थ व मानवीय संबंध।"),
                ("व्याकरण — संधि, समास और मुहावरे", 1, "संधि-विच्छेद, समास भेद, वाक्य-रचना, औपचारिक पत्र व अनुच्छेद लेखन।"),
            ],
        },
    ],
    "9": [
        {"name": "Mathematics", "icon": "∑", "meta": "80 marks", "chapters": [
            ("Number Systems", 1, "Irrational numbers, real numbers, laws of exponents."),
            ("Polynomials", 1, "Factorisation, algebraic identities."),
            ("Lines, Angles & Triangles", 1, "Parallel lines, congruence rules (SSS, SAS, ASA)."),
            ("Surface Areas, Volumes & Statistics", 0, "Cone, sphere, hemisphere, histograms."),
        ]},
        {"name": "Science", "icon": "⚗", "meta": "80 marks", "chapters": [
            ("Matter & Atoms and Molecules", 1, "States of matter, mole concept, atomic structure."),
            ("Fundamental Unit of Life & Tissues", 1, "Cell organelles, plant & animal tissues."),
            ("Motion, Force & Gravitation", 1, "Equations of motion, Newton's laws, universal gravitation."),
        ]},
    ],
    "11": [
        {"name": "Physics", "icon": "⚛", "meta": "70 marks theory", "chapters": [
            ("Kinematics & Laws of Motion", 1, "Vectors, projectile motion, friction, circular motion."),
            ("Work, Energy, Power & Rotational Motion", 1, "Work-energy theorem, torque, moment of inertia."),
        ]},
        {"name": "Chemistry", "icon": "⚗", "meta": "70 marks theory", "chapters": [
            ("Mole Concept & Atomic Structure", 1, "Stoichiometry, quantum numbers, Bohr model."),
            ("Chemical Bonding & Thermodynamics", 1, "VSEPR, enthalpy, Hess's law, equilibrium."),
        ]},
        {"name": "Mathematics", "icon": "∑", "meta": "80 marks", "chapters": [
            ("Sets, Relations & Trigonometry", 1, "Functions, radian measure, trigonometric identities."),
            ("Sequences, Straight Lines & Calculus", 1, "AP/GP, limits & derivatives."),
        ]},
    ],
    "12": [
        {"name": "Physics", "icon": "⚛", "meta": "70 marks theory", "chapters": [
            ("Electrostatics & Current Electricity", 1, "Gauss's law, capacitance, Kirchhoff's laws."),
            ("Magnetism, EMI & AC", 1, "Biot-Savart law, Faraday's law, LCR resonance."),
            ("Ray & Wave Optics + Semiconductors", 1, "Mirror/lens formulas, interference, diodes & logic gates."),
        ]},
        {"name": "Chemistry", "icon": "⚗", "meta": "70 marks theory", "chapters": [
            ("Solutions, Electrochemistry & Kinetics", 1, "Raoult's law, Nernst equation, Arrhenius equation."),
            ("Coordination & Organic Mechanisms", 1, "CFT, SN1/SN2, Aldol & Cannizzaro."),
        ]},
        {"name": "Mathematics", "icon": "∑", "meta": "80 marks", "chapters": [
            ("Matrices, Determinants & Continuity", 1, "Inverse, chain rule, application of derivatives."),
            ("Integrals, Differential Equations & Probability", 1, "Integration by parts, Bayes theorem."),
        ]},
    ],
}

for _c in ("6", "7", "8"):
    SEED_SYLLABUS[_c] = [
        {"name": "Mathematics", "icon": "∑", "meta": f"Class {_c} foundations", "chapters": [
            ("Number Operations & Algebra Basics", 0, "Place value, fractions, decimals, linear expressions."),
            ("Geometry & Mensuration", 0, "Angles, triangles, perimeter & area."),
        ]},
        {"name": "Science", "icon": "⚗", "meta": f"Class {_c} curiosity", "chapters": [
            ("Matter, Light & Circuits", 0, "Nutrients, water cycle, shadows, simple circuits."),
        ]},
    ]


def ensure_default_study_seed(db: KyrosDatabase) -> int:
    """Seed Class 6-12 CBSE baseline syllabus ONLY if no subjects exist yet."""
    with db.connect() as conn:
        existing = conn.execute("SELECT COUNT(*) FROM study_subjects").fetchone()[0]
        if existing > 0:
            return 0
        ts = now_iso()
        inserted_chapters = 0
        for cls, subj_list in SEED_SYLLABUS.items():
            for s in subj_list:
                cur = conn.execute(
                    """
                    INSERT INTO study_subjects(class_level, name, icon, meta, source, created_at)
                    VALUES(?, ?, ?, ?, 'kyros-seed', ?)
                    """,
                    (cls, s["name"], s["icon"], s["meta"], ts),
                )
                sid = cur.lastrowid
                for title, important, key_topics in s["chapters"]:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO study_chapters(subject_id, title, key_topics, important, status)
                        VALUES(?, ?, ?, ?, 'not_started')
                        """,
                        (sid, title, key_topics, int(important)),
                    )
                    inserted_chapters += 1
        return inserted_chapters


def inspect_external_sqlite(raw_path: str) -> Dict[str, Any]:
    """Safely inspect an external SQLite database in strict read-only URI mode."""
    p = Path(raw_path).expanduser().resolve()
    if not p.is_file():
        return {"ok": False, "error": f"Database file not found: {p}"}
    try:
        conn = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"Unable to open SQLite file read-only: {exc}"}

    try:
        tables: List[Dict[str, Any]] = []
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall():
            tname = row["name"]
            cnt = conn.execute(f'SELECT COUNT(*) FROM "{tname.replace(chr(34), "")}"').fetchone()[0]
            cols = [c["name"] for c in conn.execute(f'PRAGMA table_info("{tname.replace(chr(34), "")}")').fetchall()]
            tables.append({"name": tname, "rows": cnt, "columns": cols})
        return {
            "ok": True,
            "path": str(p),
            "size_bytes": p.stat().st_size,
            "tables": tables,
            "detected_schema": _detect_schema({t["name"] for t in tables}),
        }
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"Failed reading schema: {exc}"}
    finally:
        conn.close()


def _detect_schema(table_names: set[str]) -> str:
    if {"subjects", "chapters", "tasks"}.issubset(table_names):
        return "study_command_center"
    if {"study_subjects", "study_chapters"}.issubset(table_names):
        return "kyros_v1"
    if {"AreasOfKnowledge", "Resources", "StudySessions"}.issubset(table_names):
        return "study_tracker"
    if "tasks" in table_names and len(table_names) <= 3:
        return "boards_tasks"
    return "generic"


def import_external_sqlite(
    db: KyrosDatabase, raw_path: str, class_level: str = "10"
) -> Dict[str, Any]:
    """Safely import subjects, chapters, tasks, tests, and reminders from a read-only SQLite file."""
    info = inspect_external_sqlite(raw_path)
    if not info.get("ok"):
        return info

    src_path = Path(info["path"])
    schema = info["detected_schema"]
    counts = {"subjects": 0, "chapters": 0, "tasks": 0, "tests": 0, "reminders": 0}

    src = sqlite3.connect(f"file:{src_path.as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        ensure_default_study_seed(db)
        ts = now_iso()
        with db.connect() as dst:
            subj_id_map: Dict[Any, int] = {}
            chap_id_map: Dict[Any, int] = {}

            table_set = {t["name"] for t in info["tables"]}

            if "subjects" in table_set or "study_subjects" in table_set:
                tname = "study_subjects" if "study_subjects" in table_set else "subjects"
                for row in src.execute(f"SELECT * FROM {tname}").fetchall():
                    r = dict(row)
                    name = str(r.get("name") or "").strip()
                    if not name:
                        continue
                    cls = str(r.get("class_level") or class_level)
                    existing = dst.execute(
                        "SELECT id FROM study_subjects WHERE class_level = ? AND name = ?",
                        (cls, name),
                    ).fetchone()
                    if existing:
                        subj_id_map[r.get("id")] = int(existing["id"])
                    else:
                        cur = dst.execute(
                            """
                            INSERT INTO study_subjects(class_level, name, icon, meta, source, created_at)
                            VALUES(?, ?, ?, ?, ?, ?)
                            """,
                            (cls, name, str(r.get("icon") or "◎"), str(r.get("meta") or r.get("code") or "Imported"), f"import:{src_path.name}", ts),
                        )
                        subj_id_map[r.get("id")] = int(cur.lastrowid)
                        counts["subjects"] += 1

            if "chapters" in table_set or "study_chapters" in table_set:
                tname = "study_chapters" if "study_chapters" in table_set else "chapters"
                for row in src.execute(f"SELECT * FROM {tname}").fetchall():
                    r = dict(row)
                    title = str(r.get("title") or r.get("name") or "").strip()
                    sid = subj_id_map.get(r.get("subject_id"))
                    if not title or not sid:
                        continue
                    existing = dst.execute(
                        "SELECT id FROM study_chapters WHERE subject_id = ? AND title = ?",
                        (sid, title),
                    ).fetchone()
                    if existing:
                        chap_id_map[r.get("id")] = int(existing["id"])
                    else:
                        status = str(r.get("status") or "not_started")
                        if status not in ("not_started", "in_progress", "revised", "mastered"):
                            status = "not_started"
                        cur = dst.execute(
                            """
                            INSERT INTO study_chapters(subject_id, title, key_topics, important, status, notes)
                            VALUES(?, ?, ?, ?, ?, ?)
                            """,
                            (sid, title, str(r.get("key_topics") or r.get("unit_name") or ""), int(r.get("important") or 0), status, str(r.get("notes") or r.get("source_note") or "")),
                        )
                        chap_id_map[r.get("id")] = int(cur.lastrowid)
                        counts["chapters"] += 1

            if "tasks" in table_set or "study_tasks" in table_set:
                tname = "study_tasks" if "study_tasks" in table_set else "tasks"
                for row in src.execute(f"SELECT * FROM {tname}").fetchall():
                    r = dict(row)
                    title = str(r.get("title") or r.get("task") or "").strip()
                    if not title:
                        continue
                    subj_prefix = str(r.get("subject") or "").strip()
                    full_title = f"{subj_prefix}: {title}" if subj_prefix and not title.startswith(subj_prefix) else title
                    done_val = 1 if (r.get("done") or r.get("status") == "done") else 0
                    due_val = str(r.get("due_date") or r.get("day") or "")
                    dup = dst.execute(
                        "SELECT id FROM study_tasks WHERE title = ? AND due_date = ?",
                        (full_title, due_val),
                    ).fetchone()
                    if not dup:
                        dst.execute(
                            """
                            INSERT INTO study_tasks(subject_id, chapter_id, title, task_type, due_date, priority, done, notes, created_at, completed_at)
                            VALUES(?, ?, ?, 'study', ?, 'medium', ?, ?, ?, ?)
                            """,
                            (
                                subj_id_map.get(r.get("subject_id")),
                                chap_id_map.get(r.get("chapter_id")),
                                full_title,
                                due_val,
                                done_val,
                                str(r.get("notes") or f"Imported from {src_path.name}"),
                                str(r.get("created_at") or ts),
                                ts if done_val else "",
                            ),
                        )
                        counts["tasks"] += 1

            if "tests" in table_set or "study_tests" in table_set:
                tname = "study_tests" if "study_tests" in table_set else "tests"
                for row in src.execute(f"SELECT * FROM {tname}").fetchall():
                    r = dict(row)
                    title = str(r.get("title") or "").strip()
                    if not title:
                        continue
                    tdate = str(r.get("test_date") or ts[:10])
                    dup = dst.execute(
                        "SELECT id FROM study_tests WHERE title = ? AND test_date = ?",
                        (title, tdate),
                    ).fetchone()
                    if not dup:
                        dst.execute(
                            """
                            INSERT INTO study_tests(subject_id, chapter_id, title, score, max_score, test_date, notes, created_at)
                            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                subj_id_map.get(r.get("subject_id")),
                                chap_id_map.get(r.get("chapter_id")),
                                title,
                                float(r.get("score") or 0),
                                max(1.0, float(r.get("max_score") or r.get("total") or 100)),
                                tdate,
                                str(r.get("notes") or ""),
                                ts,
                            ),
                        )
                        counts["tests"] += 1

            if "Resources" in table_set:
                for row in src.execute("SELECT * FROM Resources").fetchall():
                    r = dict(row)
                    name = str(r.get("name") or "").strip()
                    if not name:
                        continue
                    done_val = 1 if r.get("status") == "completed" else 0
                    dup = dst.execute("SELECT id FROM study_tasks WHERE title = ?", (name,)).fetchone()
                    if not dup:
                        dst.execute(
                            """
                            INSERT INTO study_tasks(title, task_type, done, notes, created_at, completed_at)
                            VALUES(?, 'study', ?, ?, ?, ?)
                            """,
                            (name, done_val, str(r.get("notes") or r.get("type") or ""), ts, ts if done_val else ""),
                        )
                        counts["tasks"] += 1

            dst.execute(
                """
                INSERT INTO import_logs(source_path, source_schema, imported_counts_json, imported_at)
                VALUES(?, ?, ?, ?)
                """,
                (str(src_path), schema, json.dumps(counts), ts),
            )
        return {"ok": True, "source": str(src_path), "schema": schema, "imported": counts}
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"Import failed safely (original file untouched): {exc}"}
    finally:
        src.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or safely import an existing study.db read-only.")
    parser.add_argument("--inspect", help="Inspect SQLite schema/counts without modifying anything.")
    parser.add_argument("--import-db", help="Import study records read-only into KYROS V1 SQLite DB.")
    parser.add_argument("--target-db", default=str(DB_PATH), help="Destination KYROS V1 SQLite path.")
    args = parser.parse_args()

    if args.inspect:
        print(json.dumps(inspect_external_sqlite(args.inspect), indent=2))
        return 0
    if args.import_db:
        db = KyrosDatabase(Path(args.target_db))
        print(json.dumps(import_external_sqlite(db, args.import_db), indent=2))
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
