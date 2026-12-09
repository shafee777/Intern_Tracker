"""One-off audit: reconcile taxonomy counts against the report."""
import json
from pathlib import Path

TAX_PATH = Path("data/role_taxonomy.json")

def main():
    t = json.loads(TAX_PATH.read_text(encoding="utf-8"))
    roles = t["roles"]

    aliases = [a for r in roles for a in r["title_aliases"]]
    cues = [c for r in roles for c in r["responsibility_cues"]]
    specializations = [s for r in roles for s in r["specializations"]]

    print("=" * 60)
    print("TAXONOMY AUDIT")
    print("=" * 60)
    print(f"taxonomy_version      : {t.get('taxonomy_version')}")
    print(f"role_families declared: {len(t['role_families'])}")
    print(f"role entries          : {len(roles)}")
    print(f"unique role_ids       : {len({r['role_id'] for r in roles})}")
    print(f"total aliases         : {len(aliases)}")
    print(f"unique aliases        : {len(set(aliases))}")
    print(f"total cues            : {len(cues)}")
    print(f"unique cues           : {len(set(cues))}")
    print(f"total specializations : {len(specializations)}")
    print(f"unique specializations: {len(set(specializations))}")
    print()

    # Employment type distribution
    from collections import Counter
    print("employment_type distribution:")
    for et, n in sorted(Counter(r["employment_type"] for r in roles).items()):
        print(f"  {et:15s} {n}")
    print()

    # Family distribution
    print("role_family distribution:")
    for fam, n in sorted(Counter(r["role_family"] for r in roles).items()):
        print(f"  {fam:35s} {n}")
    print()

    # Duplicate check (should already be zero, but confirm)
    dup_aliases = [a for a, n in Counter(aliases).items() if n > 1]
    if dup_aliases:
        print(f"!! DUPLICATE ALIASES ({len(dup_aliases)}):")
        for a in dup_aliases[:10]:
            print(f"   {a}")
    else:
        print("No duplicate aliases (as required).")

if __name__ == "__main__":
    main()