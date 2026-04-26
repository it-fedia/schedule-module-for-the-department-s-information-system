import json
from pathlib import Path


def load_mappings(path: Path):
    if not path.exists():
        return {"rules": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"rules": []}
        if "rules" not in data or not isinstance(data["rules"], list):
            data["rules"] = []
        return data
    except Exception:
        return {"rules": []}


def save_mappings(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def add_rule(path: Path, when: dict, assign: dict):
    data = load_mappings(path)

    rule = {
        "when": {
            "group": (when.get("group") or "").strip(),
            "disc_key": (when.get("disc_key") or "").strip(),
            "kind": (when.get("kind") or "").strip(),
        },
        "assign": {
            "teacher": (assign.get("teacher") or "").strip(),
        }
    }

    if not rule["when"]["group"] or not rule["when"]["disc_key"] or not rule["when"]["kind"]:
        return data
    if not rule["assign"]["teacher"]:
        return data

    rules = data.get("rules", [])

    # удаляем старое правило для этого же точного слота
    rules = [
        r for r in rules
        if not (
            isinstance(r, dict)
            and (r.get("when", {}).get("group", "") or "").strip() == rule["when"]["group"]
            and (r.get("when", {}).get("disc_key", "") or "").strip() == rule["when"]["disc_key"]
            and (r.get("when", {}).get("kind", "") or "").strip() == rule["when"]["kind"]
        )
    ]

    rules.append(rule)
    data["rules"] = rules
    save_mappings(path, data)
    return data


def apply_mappings(df, mappings):
    """
    Применяем ТОЛЬКО точные ручные правила:
    group + disc_key + kind -> teacher
    """
    if "rules" not in mappings:
        return df

    out = df.copy()

    if "Преподаватель" not in out.columns:
        out["Преподаватель"] = None

    for rule in mappings["rules"]:
        if not isinstance(rule, dict):
            continue

        w = rule.get("when", {})
        a = rule.get("assign", {})

        group = (w.get("group") or "").strip()
        disc_key = (w.get("disc_key") or "").strip()
        kind = (w.get("kind") or "").strip()
        teacher = (a.get("teacher") or "").strip()

        if not group or not disc_key or not kind or not teacher:
            continue

        mask = (
            out["Учебная группа"].astype(str).str.strip().eq(group) &
            out["disc_key"].astype(str).str.strip().eq(disc_key) &
            out["Вид_занятия_норм"].astype(str).str.strip().eq(kind)
        )

        out.loc[mask, "Преподаватель"] = teacher

    return out