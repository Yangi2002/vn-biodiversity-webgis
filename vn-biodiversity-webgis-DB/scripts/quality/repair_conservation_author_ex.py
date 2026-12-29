"""Preview false EX author links; --execute requires the exact reviewed plan hash.

Run using LLM-Training's Python. Never rewrites raw species text or valid Red List profiles.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "vn-biodiversity-webgis-LLM-Training"
sys.path.insert(0, str(ROOT / "src"))

from biodiversity_ai.assistant.dataset_build import load_env_file
from biodiversity_ai.assistant.ingestion.postgres import PostgresSettings
from biodiversity_ai.assistant.knowledge.common import digest
from biodiversity_ai.assistant.knowledge.quality_v2 import valid_criteria


def author_false_positive(row):
    if row["category_code"] != "EX" or valid_criteria(row["criteria_code"]):
        return False
    matched = row["matched_text"]
    context = row.get("context") or ""
    # Require a literal lowercase botanical authorship "ex" followed by a name/year.
    return bool(
        re.search(r"\bex\s+[A-Z][A-Za-zÀ-ỹ. -]*,?\s*(?:18|19|20)\d{2}\b", matched)
        and matched in context
    )


def collect(conn, schema):
    from psycopg import sql

    query = sql.SQL("""SELECT to_jsonb(l),to_jsonb(t),
          (SELECT jsonb_agg(jsonb_build_object('profile_id',p.profile_id,
              'redlist_category',p.redlist_category,'page_url',p.page_url))
           FROM {s}.species_vnredlist_matches m JOIN {s}.vnredlist_profiles p ON p.profile_id=m.profile_id
           WHERE m.source_table=l.source_table AND m.species_id=l.species_id)
        FROM {s}.species_conservation_terms l JOIN {s}.conservation_terms t ON t.term_id=l.term_id
        WHERE t.category_code='EX' ORDER BY l.source_table,l.species_id,l.term_id,l.source_field,l.matched_text
        """).format(s=sql.Identifier(schema))
    repairs, flagged = [], []
    for link, term, profiles in conn.execute(query):
        row = {
            **link,
            "category_code": term["category_code"],
            "criteria_code": term["criteria_code"],
        }
        if not author_false_positive(row):
            continue
        categories = {p["redlist_category"] for p in (profiles or []) if p.get("redlist_category")}
        context_categories = re.findall(
            r"Phân hạng bảo tồn\s*[:：]?\s*(CR|EN|VU|NT|LC|DD|NE|EW|EX)\b",
            link.get("context") or "",
            re.IGNORECASE,
        )
        known = categories or {c.upper() for c in context_categories}
        item = {
            "link": link,
            "term": term,
            "profiles": profiles or [],
            "authoritative_categories": sorted(known),
            "reason": "botanical_author_ex_was_parsed_as_extinction",
        }
        if known and "EX" not in known:
            repairs.append(item)
        else:
            flagged.append(item)
    return {
        "kind": "conservation_author_ex_repair_plan_v1",
        "schema": schema,
        "remove_false_links": repairs,
        "manual_review_only": flagged,
        "raw_text_or_profiles_updated": False,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--env-file", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    p.add_argument("--expected-plan-sha256")
    a = p.parse_args()
    import psycopg
    from psycopg import sql

    load_env_file(a.env_file)
    settings = PostgresSettings.from_env()
    options = (
        "-c default_transaction_read_only=off"
        if a.execute
        else "-c default_transaction_read_only=on"
    )
    with psycopg.connect(settings.dsn, connect_timeout=7, options=options) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        conn.execute("SET LOCAL statement_timeout='30s'")
        if a.execute:
            conn.execute(
                sql.SQL(
                    "LOCK TABLE {}.species_conservation_terms, {}.conservation_terms IN SHARE ROW EXCLUSIVE MODE"
                ).format(sql.Identifier(settings.schema), sql.Identifier(settings.schema))
            )
        plan = collect(conn, settings.schema)
        signature = digest(plan)
        if a.execute and a.expected_plan_sha256 != signature:
            raise ValueError("Plan changed or hash missing; preview again before applying")
        a.output.parent.mkdir(parents=True, exist_ok=True)
        # Full pre-change row backup is mandatory and written before any deletion.
        with a.output.open("x", encoding="utf-8") as f:
            json.dump(
                {
                    "plan_sha256": signature,
                    "plan": plan,
                    "mode": "apply_backup" if a.execute else "preview",
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        removed = 0
        if a.execute:
            for item in plan["remove_false_links"]:
                link = item["link"]
                result = conn.execute(
                    sql.SQL("""DELETE FROM {s}.species_conservation_terms
                    WHERE source_table=%s AND species_id=%s AND term_id=%s AND source_field=%s AND matched_text=%s""").format(
                        s=sql.Identifier(settings.schema)
                    ),
                    tuple(
                        link[k]
                        for k in (
                            "source_table",
                            "species_id",
                            "term_id",
                            "source_field",
                            "matched_text",
                        )
                    ),
                )
                if result.rowcount != 1:
                    raise ValueError("Repair row changed; transaction rolled back")
                removed += result.rowcount
                conn.execute(
                    sql.SQL("""DELETE FROM {s}.conservation_terms t WHERE t.term_id=%s
                    AND NOT EXISTS(SELECT 1 FROM {s}.species_conservation_terms l WHERE l.term_id=t.term_id)""").format(
                        s=sql.Identifier(settings.schema)
                    ),
                    (link["term_id"],),
                )
        print(
            json.dumps(
                {
                    "status": "repaired" if a.execute else "preview_only",
                    "false_links": len(plan["remove_false_links"]),
                    "manual_review": len(plan["manual_review_only"]),
                    "removed": removed,
                    "plan_sha256": signature,
                    "saved": str(a.output),
                    "database_modified": a.execute,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001 -- never expose credentials in DB errors
        print(
            f"Repair failed ({type(error).__name__}); transaction not committed. Check plan/output path.",
            file=sys.stderr,
        )
        raise SystemExit(1)
