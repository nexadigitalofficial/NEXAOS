"""
NEXA PropTech Intelligence Engine
=================================
1. NEXA Buy-Score (0-100) & Automated Real-Estate Trap Detector:
   - Detects fractional shares ('daire hissesi' / 'hisseli') and excludes them from full-ownership medians.
   - Flags gross/net area inflation (gross/net > 1.35).
   - Evaluates net TL/m2 discount vs neighborhood median, building age, floor (kot/bodrum vs mid-floor),
     title deed (Kat Mülkiyeti vs Kat İrtifakı vs Tapu Yok), mortgage eligibility, occupancy (Boş vs Kiracılı),
     elevator, and parking.
2. Office Portfolio Snapshot & Daily Price-Drop Diff Radar:
   - Persists per-office snapshots under data/office_snapshots/<office_key>/.
   - Computes exact price drops (TL & %), price increases, newly added listings, and removed/sold listings.
"""

from __future__ import annotations

import json
import re
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


BASE_DIR = Path(__file__).resolve().parent
SNAPSHOT_ROOT = BASE_DIR / "data" / "office_snapshots"


def parse_price_tl(val: Any) -> int:
    if isinstance(val, (int, float)):
        return max(0, int(val))
    digits = re.sub(r"[^\d]", "", str(val or ""))
    return int(digits) if digits else 0


def parse_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    return float(m.group(1)) if m else None


def extract_listing_id(item: Dict[str, Any]) -> str:
    lid = str(item.get("id") or item.get("ilan_no") or "").strip()
    if lid:
        return lid
    url = str(item.get("url") or item.get("link") or "")
    m = re.search(r"(\d{7,12})/detay", url)
    if m:
        return m.group(1)
    return url.strip().rstrip("/") or str(item.get("title") or "")[:64]


def _norm_tr(text: str) -> str:
    return (
        str(text or "")
        .replace("İ", "i")
        .replace("I", "i")
        .lower()
        .replace("ı", "i")
        .replace("ğ", "g")
        .replace("ü", "u")
        .replace("ş", "s")
        .replace("ö", "o")
        .replace("ç", "c")
    )


def detect_fractional_share(item: Dict[str, Any]) -> bool:
    hay = _norm_tr(f"{item.get('title', '')} {item.get('tapu', '')} {item.get('tapu_durumu', '')}")
    return any(tok in hay for tok in ("daire hissesi", "hisseli tapu", "arsa hissesi", "tarla hissesi", "hisse satilik"))


def score_listing(item: Dict[str, Any], median_net_unit: Optional[float] = None) -> Dict[str, Any]:
    """Compute 0-100 NEXA Buy-Score with transparent red/green flags."""
    price = parse_price_tl(item.get("price") or item.get("fiyat") or item.get("fiyat_num"))
    m2_gross = parse_float(item.get("m2_gross") or item.get("brut_m2") or item.get("m2_brut"))
    m2_net = parse_float(item.get("m2_net") or item.get("net_m2")) or m2_gross

    red_flags: List[str] = []
    green_flags: List[str] = []

    is_share = detect_fractional_share(item)
    if is_share:
        return {
            "id": extract_listing_id(item),
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "price_tl": price,
            "m2_gross": m2_gross,
            "m2_net": m2_net,
            "unit_price_net": None,
            "discount_vs_median_pct": None,
            "score": 5,
            "verdict": "TUZAK / HİSSE",
            "is_fractional_share": True,
            "red_flags": ["Tam mülkiyet değil: Hisseli tapu / daire hissesi tespit edildi."],
            "green_flags": [],
        }

    score = 62.0  # neutral institutional baseline

    # 1. Unit price (Net TL/m2) & discount vs median
    unit_net = round(price / m2_net, 2) if (price > 0 and m2_net and m2_net > 0) else None
    discount_pct = None
    if unit_net and median_net_unit and median_net_unit > 0:
        discount_pct = round(((median_net_unit - unit_net) / median_net_unit) * 100.0, 1)
        if discount_pct >= 15:
            score += 16
            green_flags.append(f"Medyanın %{discount_pct:.1f} altında güçlü net m² fiyatı.")
        elif discount_pct >= 5:
            score += 9
            green_flags.append(f"Medyanın %{discount_pct:.1f} altında dengeli net m² fiyatı.")
        elif discount_pct <= -25:
            score -= 14
            red_flags.append(f"Medyanın %{abs(discount_pct):.1f} üzerinde yüksek net m² fiyatı.")
        elif discount_pct <= -10:
            score -= 6

    # 2. Gross / Net inflation detector
    if m2_gross and m2_net and m2_net > 0:
        ratio = m2_gross / m2_net
        if ratio >= 1.5:
            score -= 18
            red_flags.append(f"Aşırı Brüt/Net farkı ({int(m2_gross)} → {int(m2_net)} m², {ratio:.2f}x).")
        elif ratio >= 1.35:
            score -= 9
            red_flags.append(f"Yüksek Brüt/Net farkı ({int(m2_gross)} → {int(m2_net)} m²).")

    # 3. Title deed & mortgage eligibility
    tapu = _norm_tr(item.get("tapu_durumu") or item.get("tapu") or "")
    kredi = _norm_tr(item.get("krediye_uygun") or item.get("kredi") or "")
    if "tapu kaydi yok" in tapu or "tapusuz" in tapu:
        score -= 28
        red_flags.append("Tapu kaydı yok / kritik tapu çelişkisi.")
    elif "kat mulkiyet" in tapu:
        score += 8
        green_flags.append("Kat Mülkiyetli (İskanlı).")
    elif "kat irtifak" in tapu:
        score -= 4
        red_flags.append("Kat İrtifaklı (iskan durumu belediyeden teyit edilmeli).")

    if kredi in ("hayir", "false", "0", "uygun degil"):
        score -= 16
        red_flags.append("Krediye uygun değil (finansman/likidite riski).")
    elif kredi in ("evet", "true", "1", "uygun"):
        score += 4

    # 4. Building age
    age_raw = _norm_tr(item.get("bina_yasi") or item.get("age") or "")
    if age_raw:
        if age_raw.startswith("0") or "sifir" in age_raw:
            score += 14
            green_flags.append("Sıfır bina (deprem & tadilat riski minimum).")
        else:
            age_num = parse_float(age_raw)
            if age_num is not None:
                if age_num <= 5:
                    score += 10
                    green_flags.append(f"Genç bina ({int(age_num)} yaş).")
                elif age_num <= 15:
                    score += 4
                elif age_num >= 31:
                    score -= 6
                    red_flags.append("31+ yaşlı yapı (deprem/tesisat kontrolü gerekir).")

    # 5. Occupancy
    occ = _norm_tr(item.get("kullanim_durumu") or item.get("occupancy") or "")
    if "bos" in occ:
        score += 7
        green_flags.append("Boş ve hemen teslim/oturuma hazır.")
    elif "kiraci" in occ:
        score -= 7
        red_flags.append("Kiracılı (tahliye taahhüdü ve kira kontratı incelenmeli).")

    # 6. Floor, Elevator & Parking
    floor = _norm_tr(item.get("bulundugu_kat") or item.get("floor") or "")
    elev = _norm_tr(item.get("asansor") or "")
    park = _norm_tr(item.get("otopark") or "")

    if any(k in floor for k in ("kot", "bodrum", "bahce kati")):
        score -= 7
        red_flags.append("Kot / zemin altı kat (gün ışığı ve nem kontrolü şart).")
    elif floor in ("1", "2", "3", "ara kat"):
        score += 3

    if elev in ("var", "evet", "true"):
        score += 4
        green_flags.append("Asansörlü.")
    elif elev in ("yok", "hayir", "false") and floor not in ("1", "giris", "yuksek giris"):
        score -= 6
        red_flags.append("Üst katta asansör yok.")

    if "kapali" in park:
        score += 6
        green_flags.append("Kapalı otopark mevcut.")
    elif "acik" in park:
        score += 3
    elif park in ("yok", "hayir"):
        score -= 5
        red_flags.append("Otopark yok.")

    final_score = int(round(max(0.0, min(100.0, score))))
    if final_score >= 78:
        verdict = "FIRSAT"
    elif final_score >= 62:
        verdict = "MANTIKLI"
    elif final_score >= 45:
        verdict = "DİKKAT"
    else:
        verdict = "RİSKLİ"

    return {
        "id": extract_listing_id(item),
        "title": item.get("title", ""),
        "url": item.get("url", ""),
        "price_tl": price,
        "m2_gross": m2_gross,
        "m2_net": m2_net,
        "unit_price_net": unit_net,
        "discount_vs_median_pct": discount_pct,
        "score": final_score,
        "verdict": verdict,
        "is_fractional_share": False,
        "red_flags": red_flags,
        "green_flags": green_flags,
    }


def score_listing_batch(listings: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Score a batch of listings using clean full-ownership median net TL/m2."""
    valid_units = []
    for it in listings:
        if detect_fractional_share(it):
            continue
        p = parse_price_tl(it.get("price") or it.get("fiyat") or it.get("fiyat_num"))
        m2 = parse_float(it.get("m2_net") or it.get("net_m2")) or parse_float(it.get("m2_gross") or it.get("brut_m2"))
        if p > 0 and m2 and m2 > 0:
            valid_units.append(p / m2)

    median_unit = round(statistics.median(valid_units), 2) if valid_units else None
    scored = [score_listing(it, median_net_unit=median_unit) for it in listings]
    scored.sort(key=lambda x: x["score"], reverse=True)

    return {
        "total_input": len(listings),
        "full_ownership_count": sum(1 for x in scored if not x["is_fractional_share"]),
        "excluded_fractional_shares": sum(1 for x in scored if x["is_fractional_share"]),
        "median_net_tl_m2": median_unit,
        "top_pick": scored[0] if scored else None,
        "ranked_listings": scored,
    }


# ==============================================================================
# OFFICE SNAPSHOT & DAILY PRICE-DROP DIFF RADAR
# ==============================================================================
def _safe_office_key(office_key: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", (office_key or "unknown").lower()).strip("_")
    return cleaned[:64] or "unknown"


def _index_listings(listings: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    idx: Dict[str, Dict[str, Any]] = {}
    for item in listings:
        lid = extract_listing_id(item)
        if not lid:
            continue
        idx[lid] = {
            "id": lid,
            "title": item.get("title") or item.get("baslik") or "",
            "price_tl": parse_price_tl(item.get("price") or item.get("fiyat") or item.get("fiyat_num")),
            "price_str": item.get("price") or item.get("fiyat_str") or "",
            "url": item.get("url") or item.get("link") or "",
            "advisor": item.get("advisor") or item.get("danisman") or "",
            "location": item.get("location") or item.get("konum") or "",
        }
    return idx


def record_and_diff_office_snapshot(
    office_key: str,
    current_listings: List[Dict[str, Any]],
    snapshot_root: Optional[Path] = None,
    save: bool = True,
) -> Dict[str, Any]:
    """Compare current office listings against previous snapshot and detect price drops, new & removed listings."""
    root = snapshot_root or SNAPSHOT_ROOT
    safe_key = _safe_office_key(office_key)
    office_dir = root / safe_key
    office_dir.mkdir(parents=True, exist_ok=True)
    latest_file = office_dir / "latest.json"

    curr_idx = _index_listings(current_listings)
    now_iso = datetime.now(timezone.utc).isoformat()

    prev_idx: Dict[str, Dict[str, Any]] = {}
    prev_ts: Optional[str] = None
    if latest_file.exists():
        try:
            prev_obj = json.loads(latest_file.read_text(encoding="utf-8"))
            prev_idx = prev_obj.get("listings_by_id") or {}
            prev_ts = prev_obj.get("captured_at")
        except Exception:
            prev_idx = {}

    price_drops: List[Dict[str, Any]] = []
    price_increases: List[Dict[str, Any]] = []
    new_listings: List[Dict[str, Any]] = []
    removed_listings: List[Dict[str, Any]] = []

    for lid, cur in curr_idx.items():
        if lid not in prev_idx:
            new_listings.append(cur)
        else:
            old = prev_idx[lid]
            old_p = int(old.get("price_tl") or 0)
            new_p = int(cur.get("price_tl") or 0)
            if old_p > 0 and new_p > 0 and new_p != old_p:
                diff_tl = new_p - old_p
                diff_pct = round((diff_tl / old_p) * 100.0, 2)
                entry = {
                    "id": lid,
                    "title": cur["title"],
                    "url": cur["url"],
                    "advisor": cur["advisor"],
                    "old_price_tl": old_p,
                    "new_price_tl": new_p,
                    "diff_tl": diff_tl,
                    "diff_pct": diff_pct,
                }
                if diff_tl < 0:
                    price_drops.append(entry)
                else:
                    price_increases.append(entry)

    for lid, old in prev_idx.items():
        if lid not in curr_idx:
            removed_listings.append(old)

    price_drops.sort(key=lambda x: x["diff_pct"])  # steepest drop first
    price_increases.sort(key=lambda x: x["diff_pct"], reverse=True)

    diff_report = {
        "office_key": safe_key,
        "captured_at": now_iso,
        "previous_captured_at": prev_ts,
        "has_baseline": bool(prev_idx),
        "current_total": len(curr_idx),
        "previous_total": len(prev_idx),
        "summary": {
            "price_drops": len(price_drops),
            "price_increases": len(price_increases),
            "new_listings": len(new_listings),
            "removed_listings": len(removed_listings),
        },
        "price_drops": price_drops,
        "price_increases": price_increases,
        "new_listings": new_listings[:50],
        "removed_listings": removed_listings[:50],
    }

    if save:
        snap_payload = {
            "office_key": safe_key,
            "captured_at": now_iso,
            "total": len(curr_idx),
            "listings_by_id": curr_idx,
        }
        latest_file.write_text(json.dumps(snap_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        (office_dir / "last_diff.json").write_text(json.dumps(diff_report, ensure_ascii=False, indent=2), encoding="utf-8")

    return diff_report


def get_latest_office_diff(office_key: str, snapshot_root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    root = snapshot_root or SNAPSHOT_ROOT
    safe_key = _safe_office_key(office_key)
    diff_file = root / safe_key / "last_diff.json"
    if not diff_file.exists():
        return None
    return json.loads(diff_file.read_text(encoding="utf-8"))
