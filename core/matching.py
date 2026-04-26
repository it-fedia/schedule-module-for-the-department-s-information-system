import math
from collections import defaultdict

import pandas as pd

from .normalize import _txt, best_disc_match, normalize_teacher_name
from .disc_similarity import DiscTfidfMatcher


def prepare_un_for_merge(un_expanded: pd.DataFrame) -> pd.DataFrame:
    u = un_expanded.copy()

    need_cols = ["Учебная группа", "disc_key", "Вид_работы_норм", "Преподаватель"]
    for c in need_cols:
        if c not in u.columns:
            return u.iloc[0:0].copy()

    u["Учебная группа"] = u["Учебная группа"].astype(str).map(_txt)
    u["disc_key"] = u["disc_key"].astype(str).map(_txt)
    u["Вид_работы_норм"] = u["Вид_работы_норм"].astype(str).map(_txt)
    u["Преподаватель"] = u["Преподаватель"].astype(str).map(normalize_teacher_name)

    u = u[
        (u["Учебная группа"] != "") &
        (u["disc_key"] != "") &
        (u["Вид_работы_норм"] != "") &
        (u["Преподаватель"] != "")
    ].copy()

    u = u[~u["Преподаватель"].str.lower().str.contains("вакансия", na=False)].copy()

    dedup_cols = ["Учебная группа", "disc_key", "Вид_работы_норм", "Преподаватель"]
    u = u.drop_duplicates(subset=dedup_cols).reset_index(drop=True)
    return u


def _build_teacher_reference(un_data: pd.DataFrame) -> dict[str, dict]:
    teacher_ref = {}

    if un_data is None or len(un_data) == 0:
        return teacher_ref

    need_cols = ["Преподаватель", "Учебная группа", "disc_key", "Вид_работы_норм"]
    for c in need_cols:
        if c not in un_data.columns:
            return teacher_ref

    work = un_data.copy()
    work = work.dropna(subset=["Преподаватель", "Учебная группа", "disc_key", "Вид_работы_норм"]).copy()

    for teacher, tg in work.groupby("Преподаватель"):
        teacher_name = normalize_teacher_name(teacher)
        if not teacher_name:
            continue

        discs = set(tg["disc_key"].astype(str).map(_txt))
        groups = set(tg["Учебная группа"].astype(str).map(_txt))
        triples = set(
            (
                _txt(r["disc_key"]),
                _txt(r["Вид_работы_норм"]),
                _txt(r["Учебная группа"]),
            )
            for _, r in tg.iterrows()
        )
        pairs = set(
            (
                _txt(r["disc_key"]),
                _txt(r["Вид_работы_норм"]),
            )
            for _, r in tg.iterrows()
        )

        teacher_ref[teacher_name] = {
            "discs": discs,
            "groups": groups,
            "triples": triples,
            "pairs": pairs,
        }

    return teacher_ref


def _build_pair_teacher_pool(un_data: pd.DataFrame) -> dict[tuple[str, str, str], list[str]]:
    pool = defaultdict(list)

    if un_data is None or len(un_data) == 0:
        return pool

    for _, r in un_data.iterrows():
        g = _txt(r.get("Учебная группа"))
        d = _txt(r.get("disc_key"))
        k = _txt(r.get("Вид_работы_норм"))
        t = normalize_teacher_name(r.get("Преподаватель"))
        if g and d and k and t and "вакансия" not in t.lower():
            pool[(g, d, k)].append(t)

    for key in list(pool.keys()):
        pool[key] = list(dict.fromkeys(pool[key]))

    return pool


def _init_teacher_state(merged: pd.DataFrame) -> dict[str, dict]:
    state = defaultdict(lambda: {
        "days": set(),
        "pairs_by_day": defaultdict(set),
        "slots": set(),
        "total": 0,
    })

    if "Преподаватель" not in merged.columns:
        return state

    ok = merged[merged["Преподаватель"].notna()].copy()
    if len(ok) == 0:
        return state

    for _, r in ok.iterrows():
        teacher = normalize_teacher_name(r.get("Преподаватель"))
        day = _txt(r.get("День недели"))
        pair = r.get("Пара")
        time = _txt(r.get("Время"))

        if not teacher or not day or pd.isna(pair):
            continue

        st = state[teacher]
        st["days"].add(day)
        st["pairs_by_day"][day].add(int(pair))
        st["slots"].add((day, int(pair), time))
        st["total"] += 1

    return state


def _slot_conflict(state: dict[str, dict], teacher: str, day: str, pair: int, time: str) -> bool:
    st = state.get(teacher)
    if not st:
        return False
    return (day, pair, time) in st["slots"]


def _estimate_single_pair_penalty(existing_pairs: set[int], new_pair: int) -> float:
    if not existing_pairs:
        return 0.35
    if new_pair in existing_pairs:
        return 0.0
    new_count = len(existing_pairs | {new_pair})
    if new_count >= 2:
        return -0.15
    return 0.0


def _estimate_gap_penalty(existing_pairs: set[int], new_pair: int) -> float:
    if not existing_pairs:
        return 0.0

    new_pairs = sorted(existing_pairs | {new_pair})
    gaps = 0
    for a, b in zip(new_pairs, new_pairs[1:]):
        gaps += max(0, b - a - 1)

    if gaps == 0:
        return -0.12
    return 0.18 * gaps


def _estimate_new_day_penalty(existing_days: set[str], day: str) -> float:
    if day in existing_days:
        return -0.25

    active_days = len(existing_days)
    if active_days == 0:
        return 0.10
    if active_days == 1:
        return 0.05
    if active_days in (2, 3):
        return 0.25
    return 0.45


def _estimate_overload_penalty(total_slots: int) -> float:
    if total_slots <= 12:
        return 0.0
    if total_slots <= 18:
        return 0.10
    if total_slots <= 24:
        return 0.25
    return 0.45


def _semantic_teacher_score(
    teacher: str,
    group: str,
    disc_key: str,
    kind: str,
    teacher_ref: dict[str, dict],
) -> float:
    ref = teacher_ref.get(teacher)
    if not ref:
        return math.inf

    triple = (disc_key, kind, group)
    pair = (disc_key, kind)

    if triple in ref["triples"]:
        return 0.0
    if pair in ref["pairs"] and group in ref["groups"]:
        return 0.10
    if pair in ref["pairs"]:
        return 0.20

    return math.inf


def _teacher_hint_bonus(
    teacher: str,
    teacher_hint: str,
    group: str,
    disc_key: str,
    kind: str,
    teacher_ref: dict[str, dict],
) -> float:
    teacher = normalize_teacher_name(teacher)
    teacher_hint = normalize_teacher_name(teacher_hint)

    if not teacher_hint:
        return 0.0
    if teacher != teacher_hint:
        return 0.0

    ref = teacher_ref.get(teacher_hint)
    if not ref:
        return 0.0

    triple = (disc_key, kind, group)
    pair = (disc_key, kind)

    if triple in ref["triples"]:
        return -1.20
    if pair in ref["pairs"] and group in ref["groups"]:
        return -0.95
    if pair in ref["pairs"]:
        return -0.55

    return 0.0


def _balance_penalty(
    teacher: str,
    group: str,
    disc_key: str,
    kind: str,
    pair_teacher_pool: dict[tuple[str, str, str], list[str]],
    assigned_counter: dict[tuple[str, str, str, str], int],
) -> float:
    key = (group, disc_key, kind)
    teachers = pair_teacher_pool.get(key, [])

    if len(teachers) <= 1:
        return 0.0

    teacher_load = assigned_counter.get((teacher, group, disc_key, kind), 0)
    min_load = min(assigned_counter.get((t, group, disc_key, kind), 0) for t in teachers)

    return 0.55 * max(0, teacher_load - min_load)


def _candidate_cost(
    teacher: str,
    base_match_score: float,
    group: str,
    disc_key: str,
    kind: str,
    day: str,
    pair: int,
    time: str,
    teacher_hint: str,
    teacher_state: dict[str, dict],
    teacher_ref: dict[str, dict],
    pair_teacher_pool: dict[tuple[str, str, str], list[str]],
    assigned_counter: dict[tuple[str, str, str, str], int],
) -> float:
    if _slot_conflict(teacher_state, teacher, day, pair, time):
        return math.inf

    st = teacher_state.get(teacher, {
        "days": set(),
        "pairs_by_day": defaultdict(set),
        "slots": set(),
        "total": 0,
    })

    same_day_pairs = set(st["pairs_by_day"].get(day, set()))
    existing_days = set(st["days"])
    total_slots = int(st["total"])

    semantic_cost = _semantic_teacher_score(
        teacher=teacher,
        group=group,
        disc_key=disc_key,
        kind=kind,
        teacher_ref=teacher_ref,
    )
    if math.isinf(semantic_cost):
        return math.inf

    match_cost = max(0.0, 1.0 - float(base_match_score))
    new_day_penalty = _estimate_new_day_penalty(existing_days, day)
    single_pair_penalty = _estimate_single_pair_penalty(same_day_pairs, pair)
    gap_penalty = _estimate_gap_penalty(same_day_pairs, pair)
    overload_penalty = _estimate_overload_penalty(total_slots)
    teacher_hint_bonus = _teacher_hint_bonus(
        teacher=teacher,
        teacher_hint=teacher_hint,
        group=group,
        disc_key=disc_key,
        kind=kind,
        teacher_ref=teacher_ref,
    )
    balance_penalty = _balance_penalty(
        teacher=teacher,
        group=group,
        disc_key=disc_key,
        kind=kind,
        pair_teacher_pool=pair_teacher_pool,
        assigned_counter=assigned_counter,
    )

    total_cost = (
        1.60 * match_cost +
        2.20 * semantic_cost +
        1.10 * new_day_penalty +
        0.90 * single_pair_penalty +
        0.80 * gap_penalty +
        0.70 * overload_penalty +
        1.80 * teacher_hint_bonus +
        1.40 * balance_penalty
    )
    return float(total_cost)


def _commit_teacher_assignment(
    teacher_state: dict[str, dict],
    assigned_counter: dict[tuple[str, str, str, str], int],
    teacher: str,
    group: str,
    disc_key: str,
    kind: str,
    day: str,
    pair: int,
    time: str,
) -> None:
    st = teacher_state[teacher]
    st["days"].add(day)
    st["pairs_by_day"][day].add(pair)
    st["slots"].add((day, pair, time))
    st["total"] += 1

    assigned_counter[(teacher, group, disc_key, kind)] += 1


def _collect_teacher_candidates(
    un_data: pd.DataFrame,
    group: str,
    disc_key: str,
    kind: str,
    teacher_ref: dict[str, dict],
    teacher_hint: str = "",
    best_disc: str | None = None,
) -> list[tuple[str, float, str]]:
    teacher_hint = normalize_teacher_name(teacher_hint)

    exact = un_data[
        (un_data["Учебная группа"] == group)
        & (un_data["disc_key"] == disc_key)
        & (un_data["Вид_работы_норм"] == kind)
    ]
    exact_teachers = [
        t for t in exact["Преподаватель"].dropna().astype(str).map(normalize_teacher_name).unique()
        if t and "вакансия" not in t.lower()
    ]
    if exact_teachers:
        return [(t, 0.99, "exact_group_disc_kind") for t in exact_teachers]

    pair_hit = un_data[
        (un_data["disc_key"] == disc_key)
        & (un_data["Вид_работы_норм"] == kind)
    ]
    pair_teachers = [
        t for t in pair_hit["Преподаватель"].dropna().astype(str).map(normalize_teacher_name).unique()
        if t and "вакансия" not in t.lower()
    ]
    if pair_teachers:
        return [(t, 0.82, "exact_disc_kind") for t in pair_teachers]

    if teacher_hint and "вакансия" not in teacher_hint.lower():
        hint_ref = teacher_ref.get(teacher_hint)
        if hint_ref:
            pair = (disc_key, kind)
            if pair in hint_ref["pairs"]:
                return [(teacher_hint, 0.72, "teacher_hint_only")]

    if best_disc:
        fuzzy_hit = un_data[
            (un_data["disc_key"] == best_disc)
            & (un_data["Вид_работы_норм"] == kind)
        ]
        fuzzy_teachers = [
            t for t in fuzzy_hit["Преподаватель"].dropna().astype(str).map(normalize_teacher_name).unique()
            if t and "вакансия" not in t.lower()
        ]
        if fuzzy_teachers:
            return [(t, 0.55, f"fuzzy_disc:{best_disc}") for t in fuzzy_teachers]

    return []


def _apply_validated_teacher_hints(
    merged: pd.DataFrame,
    teacher_ref: dict[str, dict],
) -> pd.DataFrame:
    df = merged.copy()

    if "teacher_hint" not in df.columns:
        return df

    if "Преподаватель" not in df.columns:
        df["Преподаватель"] = None

    for idx in df.index:
        teacher_hint = normalize_teacher_name(df.at[idx, "teacher_hint"])
        if not teacher_hint or "вакансия" in teacher_hint.lower():
            continue

        teacher_source = _txt(df.at[idx, "teacher_source"]) if "teacher_source" in df.columns else ""
        schedule_format = _txt(df.at[idx, "schedule_format"]) if "schedule_format" in df.columns else ""

        # Для TDSheet преподаватель указан в самой ячейке.
        # Но берем его только тогда, когда слот уже подтвердился РУН exact-merge,
        # иначе оставляем строку на fuzzy-проверку дисциплины.
        if teacher_source == "schedule" or schedule_format == "tdsheet":
            kind_from_run = _txt(df.at[idx, "Вид_работы_норм"]) if "Вид_работы_норм" in df.columns else ""
            teacher_from_run = normalize_teacher_name(df.at[idx, "Преподаватель"]) if "Преподаватель" in df.columns and pd.notna(df.at[idx, "Преподаватель"]) else ""
            if kind_from_run or teacher_from_run:
                df.at[idx, "Преподаватель"] = teacher_hint
            continue

        if pd.notna(df.at[idx, "Преподаватель"]) and _txt(df.at[idx, "Преподаватель"]):
            continue

        group = _txt(df.at[idx, "Учебная группа"])
        disc_key = _txt(df.at[idx, "disc_key"])
        kind = _txt(df.at[idx, "Вид_занятия_норм"])

        ref = teacher_ref.get(teacher_hint)
        if not ref:
            continue

        triple = (disc_key, kind, group)
        pair = (disc_key, kind)

        if triple in ref["triples"] or pair in ref["pairs"]:
            df.at[idx, "Преподаватель"] = teacher_hint

    return df


def fuzzy_fill_unmatched(
    merged: pd.DataFrame,
    un_data: pd.DataFrame,
    threshold_ok: float = 0.70,
):
    lowconf_rows = []

    bucket: dict[tuple[str, str], list[str]] = {}
    for _, r in un_data.iterrows():
        g = _txt(r.get("Учебная группа"))
        k = _txt(r.get("Вид_работы_норм"))
        d = _txt(r.get("disc_key"))
        if not g or not k or not d:
            continue
        bucket.setdefault((g, k), []).append(d)

    ml_models: dict[tuple[str, str], DiscTfidfMatcher] = {}
    for key, discs in bucket.items():
        uniq = list(set(discs))
        if len(uniq) >= 3:
            ml_models[key] = DiscTfidfMatcher(uniq)

    merged = merged.copy()
    if "Преподаватель" not in merged.columns:
        merged["Преподаватель"] = None
    if "teacher_hint" not in merged.columns:
        merged["teacher_hint"] = ""

    teacher_ref = _build_teacher_reference(un_data)
    pair_teacher_pool = _build_pair_teacher_pool(un_data)
    teacher_state = _init_teacher_state(merged)
    assigned_counter = defaultdict(int)

    m_unmatched = merged["Преподаватель"].isna()

    for idx in merged[m_unmatched].index:
        g = _txt(merged.at[idx, "Учебная группа"])
        k = _txt(merged.at[idx, "Вид_занятия_норм"])
        disc = _txt(merged.at[idx, "disc_key"])
        day = _txt(merged.at[idx, "День недели"])
        time = _txt(merged.at[idx, "Время"])
        teacher_hint = normalize_teacher_name(merged.at[idx, "teacher_hint"])
        pair_raw = merged.at[idx, "Пара"]

        try:
            pair = int(pair_raw)
        except Exception:
            pair = None

        if not g or not k or not disc or not day or pair is None:
            continue

        cands = bucket.get((g, k), [])
        if not cands:
            lowconf_rows.append({
                "День недели": day,
                "Пара": pair,
                "Время": time,
                "Учебная группа": g,
                "disc_key_sched": disc,
                "disc_key_best": "",
                "Вид_занятия_норм": k,
                "teacher_hint": teacher_hint,
                "suggested_teacher": "",
                "suggested_reason": "no_candidates_for_group_kind",
                "score": 0.0,
                "method": "no_candidates_for_group_kind",
            })
            continue

        best, score = best_disc_match(disc, cands)
        method = "jaccard"

        if score < threshold_ok:
            model = ml_models.get((g, k))
            if model:
                best_ml, score_ml = model.best_match(disc)
                if score_ml > score:
                    best, score = best_ml, score_ml
                    method = "ml"

        if not best or score <= 0:
            lowconf_rows.append({
                "День недели": day,
                "Пара": pair,
                "Время": time,
                "Учебная группа": g,
                "disc_key_sched": disc,
                "disc_key_best": "",
                "Вид_занятия_норм": k,
                "teacher_hint": teacher_hint,
                "suggested_teacher": "",
                "suggested_reason": "no_disc_match",
                "score": 0.0,
                "method": "no_disc_match",
            })
            continue

        if score < threshold_ok:
            lowconf_rows.append({
                "День недели": day,
                "Пара": pair,
                "Время": time,
                "Учебная группа": g,
                "disc_key_sched": disc,
                "disc_key_best": best,
                "Вид_занятия_норм": k,
                "teacher_hint": teacher_hint,
                "suggested_teacher": "",
                "suggested_reason": "too_weak",
                "score": score,
                "method": f"{method}_too_weak",
            })
            continue

        target_disc_for_teacher = best

        teacher_source = _txt(merged.at[idx, "teacher_source"]) if "teacher_source" in merged.columns else ""
        schedule_format = _txt(merged.at[idx, "schedule_format"]) if "schedule_format" in merged.columns else ""

        if teacher_hint and (teacher_source == "schedule" or schedule_format == "tdsheet"):
            merged.at[idx, "Преподаватель"] = teacher_hint
            continue

        teacher_candidates = _collect_teacher_candidates(
            un_data=un_data,
            group=g,
            disc_key=target_disc_for_teacher,
            kind=k,
            teacher_ref=teacher_ref,
            teacher_hint=teacher_hint,
            best_disc=best,
        )

        if not teacher_candidates:
            lowconf_rows.append({
                "День недели": day,
                "Пара": pair,
                "Время": time,
                "Учебная группа": g,
                "disc_key_sched": disc,
                "disc_key_best": best,
                "Вид_занятия_норм": k,
                "teacher_hint": teacher_hint,
                "suggested_teacher": "",
                "suggested_reason": f"{method}_no_teacher_candidates",
                "score": score,
                "method": f"{method}_no_teacher_candidates",
            })
            continue

        best_teacher = None
        best_cost = math.inf
        best_reason = ""

        for teacher, base_match_score, source_reason in teacher_candidates:
            effective_match_score = base_match_score * max(score, 0.20)
            if "fuzzy_disc" in source_reason:
                effective_match_score *= 0.75

            cost = _candidate_cost(
                teacher=teacher,
                base_match_score=effective_match_score,
                group=g,
                disc_key=target_disc_for_teacher,
                kind=k,
                day=day,
                pair=pair,
                time=time,
                teacher_hint=teacher_hint,
                teacher_state=teacher_state,
                teacher_ref=teacher_ref,
                pair_teacher_pool=pair_teacher_pool,
                assigned_counter=assigned_counter,
            )

            if cost < best_cost:
                best_cost = cost
                best_teacher = teacher
                best_reason = source_reason

        if best_teacher is None or math.isinf(best_cost):
            lowconf_rows.append({
                "День недели": day,
                "Пара": pair,
                "Время": time,
                "Учебная группа": g,
                "disc_key_sched": disc,
                "disc_key_best": best,
                "Вид_занятия_норм": k,
                "teacher_hint": teacher_hint,
                "suggested_teacher": "",
                "suggested_reason": f"{method}_all_conflicted",
                "score": score,
                "method": f"{method}_all_conflicted",
            })
            continue

        merged.at[idx, "Преподаватель"] = best_teacher
        _commit_teacher_assignment(
            teacher_state=teacher_state,
            assigned_counter=assigned_counter,
            teacher=best_teacher,
            group=g,
            disc_key=target_disc_for_teacher,
            kind=k,
            day=day,
            pair=pair,
            time=time,
        )

        if teacher_hint:
            lowconf_rows.append({
                "День недели": day,
                "Пара": pair,
                "Время": time,
                "Учебная группа": g,
                "disc_key_sched": disc,
                "disc_key_best": best,
                "Вид_занятия_норм": k,
                "teacher_hint": teacher_hint,
                "suggested_teacher": best_teacher,
                "suggested_reason": best_reason,
                "score": score,
                "method": f"{method}:{best_reason}",
            })

    return merged, pd.DataFrame(lowconf_rows)


def merge_schedule_with_teachers(
    sched_norm: pd.DataFrame,
    un_expanded: pd.DataFrame,
):
    un_data = prepare_un_for_merge(un_expanded)

    merged = sched_norm.merge(
        un_data,
        how="left",
        left_on=["Учебная группа", "disc_key", "Вид_занятия_норм"],
        right_on=["Учебная группа", "disc_key", "Вид_работы_норм"],
        suffixes=("_sched", "_un"),
    )

    if "Преподаватель" not in merged.columns:
        merged["Преподаватель"] = None

    teacher_ref = _build_teacher_reference(un_data)
    merged = _apply_validated_teacher_hints(merged, teacher_ref)

    merged, lowconf = fuzzy_fill_unmatched(merged, un_data)

    merged["Преподаватель"] = merged["Преподаватель"].apply(
        lambda x: normalize_teacher_name(x) if _txt(x) else None
    )

    return merged, lowconf