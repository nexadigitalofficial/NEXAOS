#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
========================================================================================
NEXA OFFICE CRAWLER™ | Ofis /ekibimiz -> userId -> Sayfa 1..N -> x * y İlan Link Motoru
========================================================================================
Çalışma Akışı:
  1. Kullanıcı ofis linkini girer:
       https://coldwellbankervip.sahibinden.com/
       veya https://coldwellbankervip.sahibinden.com/ekibimiz
  2. Ofis linki `/ekibimiz` olarak normalize edilir ve Google PageSpeed Insights
     JSON (gerekirse Selenium PageSpeed fallback) ile taranır.
  3. JSON/HTML içinden tüm danışmanların `userId` linkleri çıkarılır (x danışman).
  4. 1. danışmandan başlayarak her bir `userId` linki tekrar PageSpeed JSON ile taranır:
       - Sayfa 1'deki ilan linkleri çıkarılır.
       - Sayfa 2, 3, 4... (`pagingOffset=20, 40, 60...`) hem JSON/HTML içindeki
         sayfalama linklerinden tespit edilir hem de ardışık sayfalama ile tüm
         sayfalar taranır (yeni ilan kalmayınca durur).
  5. Tüm danışmanların (x * y) tekilleştirilmiş ilan linkleri JSON, TXT ve HTML
     raporu olarak kaydedilir ve NEXA.OS pipeline'ına ListingSummary listesi olarak döner.
========================================================================================
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class OfficeListingItem:
    """Standart ListingSummary uyumlu ilan özeti (Chromium veya PageSpeed çıktısı)."""
    listing_id: str
    title: str
    thumb_url: str
    detail_url: str


def _is_blocked_html(html_text: str) -> Optional[str]:
    """CAPTCHA / Cloudflare / 403 doğrulama ekranı varsa dürüstçe sebep döner (bypass denemez)."""
    if not html_text or len(html_text) < 400:
        return "empty_or_short_html"
    low = html_text.lower()
    for marker, reason in (
        ("just a moment", "cloudflare_challenge"),
        ("cf-mitigated", "cloudflare_challenge"),
        ("checking your browser", "cloudflare_challenge"),
        ("turnstile", "captcha_gate"),
        ("g-recaptcha", "captcha_gate"),
        ("olağandışı erişim", "rate_limit_gate"),
    ):
        if marker in low:
            return reason
    return None


def _try_chromium_fetch_html(
    url: str,
    timeout_ms: int = 25000,
    headless: bool = True,
) -> Tuple[Optional[str], str]:
    """
    Standart Playwright Chromium ile sayfayı normal şekilde açıp HTML döner.
    CAPTCHA/Cloudflare/hata durumunda bypass DENEMEZ; (None, reason) döner ve
    çağıran fonksiyon otomatik olarak PageSpeed JSON fallback metoduna geçer.
    """
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception:
        return None, "playwright_not_installed"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=headless)
            try:
                context = browser.new_context(
                    locale="tr-TR",
                    viewport={"width": 1366, "height": 900},
                )
                page = context.new_page()
                resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                status = resp.status if resp else 0
                if status >= 400:
                    return None, f"chromium_http_{status}"
                page.wait_for_timeout(1200)
                content = page.content()
                blocked = _is_blocked_html(content)
                if blocked:
                    return None, f"chromium_{blocked}"
                return content, "chromium"
            finally:
                browser.close()
    except Exception as exc:
        return None, f"chromium_error:{str(exc)[:120]}"


def extract_listings_from_html_text(html_text: str) -> Dict[str, OfficeListingItem]:
    """Standart Sahibinden HTML çıktısından ilan linklerini ve başlıklarını çıkarır."""
    items: Dict[str, OfficeListingItem] = {}
    if not html_text:
        return items

    cleaned = html_lib.unescape(html_text)
    # 1) Doğrudan /ilan/<slug>-<ID>/detay linkleri
    for m in re.finditer(
        r'href=["\']?(https?://(?:www\.)?sahibinden\.com)?(/ilan/([a-zA-Z0-9_\-]+?)-(\d{6,})/detay)["\']?',
        cleaned,
        re.IGNORECASE,
    ):
        path = m.group(2)
        slug = m.group(3)
        lid = m.group(4)
        if lid not in items:
            items[lid] = OfficeListingItem(
                listing_id=lid,
                title=slug.replace("-", " ").title(),
                thumb_url="",
                detail_url=f"https://www.sahibinden.com{path}",
            )

    # 2) Küçük görsel (lthmb_<ID>) fallback
    for m in re.finditer(r'(https?://[^"\'\s<>]*photos/\d+/\d+/\d+/lthmb_(\d{6,})[^"\'\s<>]*)', cleaned):
        thumb, lid = m.group(1), m.group(2)[:10]
        if lid in items:
            if not items[lid].thumb_url:
                items[lid].thumb_url = thumb
        else:
            items[lid] = OfficeListingItem(
                listing_id=lid,
                title=f"İlan #{lid}",
                thumb_url=thumb,
                detail_url=f"https://www.sahibinden.com/ilan/{lid}/detay",
            )
    return items


BASE_DIR = Path(__file__).resolve().parent
OFFICE_CACHE_DIR = BASE_DIR / "data" / "office_caches"


def _office_cache_file(office_origin: str) -> Path:
    host = urllib.parse.urlsplit(office_origin).netloc.lower()
    safe = re.sub(r"[^a-z0-9._-]+", "_", host) or "office"
    return OFFICE_CACHE_DIR / f"{safe}.json"


def load_office_advisor_cache(office_origin: str) -> List[Dict[str, Any]]:
    """Ofis için daha önce otomatik keşfedilmiş tüm danışman userId'lerini yükler."""
    out: List[Dict[str, Any]] = []
    seen = set()

    candidate_files = [_office_cache_file(office_origin)]
    # coldwellbankervip için mevcut doğrulanmış önbelleği de otomatik dahil et
    if "coldwellbankervip.sahibinden.com" in office_origin.lower():
        candidate_files.append(BASE_DIR / "data" / "cb_vip_ekip_linkleri.json")

    for fp in candidate_files:
        if not fp.exists():
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            for a in data.get("advisors", []):
                uid = str(a.get("user_id") or "").strip()
                if not uid or uid in seen or uid == "unmatched_store_root":
                    continue
                seen.add(uid)
                out.append({
                    "user_id": uid,
                    "id_type": a.get("id_type") or ("numeric_profile" if uid.isdigit() else "cached_verified"),
                    "name": a.get("name", ""),
                    "url": a.get("url") or f"{office_origin.rstrip('/')}/?userId={uid}",
                    "expected_count": int(a.get("expected_count") or a.get("listing_count") or 0),
                })
        except Exception:
            continue
    return out


def save_office_advisor_cache(office_origin: str, advisors: List[Dict[str, Any]]) -> Path:
    """Keşfedilen tüm tekil danışman userId'lerini kalıcı ofis önbelleğine kaydeder."""
    fp = _office_cache_file(office_origin)
    fp.parent.mkdir(parents=True, exist_ok=True)
    clean_list = []
    seen = set()
    for a in advisors:
        uid = str(a.get("user_id") or "").strip()
        if not uid or uid in seen or uid == "unmatched_store_root":
            continue
        seen.add(uid)
        clean_list.append({
            "user_id": uid,
            "id_type": a.get("id_type", "discovered"),
            "name": a.get("name", ""),
            "url": a.get("url") or f"{office_origin.rstrip('/')}/?userId={uid}",
            "expected_count": int(a.get("expected_count") or a.get("listings_found") or 0),
        })
    payload = {
        "office_origin": office_origin,
        "total_advisors": len(clean_list),
        "advisors": clean_list,
    }
    fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return fp


def _crawl_single_advisor_pages(
    adv: Dict[str, Any],
    adv_idx_label: str,
    out_dir: Path,
    page_limit: int,
    wait_sec: int,
    headless: bool,
    chromium_healthy: bool,
    fetch_chromium: Callable[..., Tuple[Optional[str], str]],
    call_psi: Callable[[str], Optional[dict]],
    extract_psi_summaries_fn: Callable[[dict], Dict[str, Any]],
    selenium_store_fn: Optional[Callable[..., Path]],
    extract_html_summaries_fn: Optional[Callable[[Path], List[Any]]],
    global_items: Dict[str, Any],
    delay_between_requests: float,
    stop_event=None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], int, bool]:
    """Tek bir danışmanın 1, 2, 3... tüm sayfalarını tarar ve ilanlarını döner."""
    uid = adv["user_id"]
    adv_url = adv["url"]
    adv_items: Dict[str, Any] = {}
    adv_listings_meta: List[Dict[str, Any]] = []
    crawled_offsets = set()
    pending_offsets: List[int] = [0]
    pages_crawled = 0

    while pending_offsets and pages_crawled < page_limit:
        if stop_event and stop_event.is_set():
            break

        offset = pending_offsets.pop(0)
        if offset in crawled_offsets:
            continue
        crawled_offsets.add(offset)
        page_no = (offset // 20) + 1
        page_url = build_advisor_paged_url(adv_url, offset)
        print(f"    [Sayfa {page_no} | offset={offset}] {page_url}")

        page_items: Dict[str, Any] = {}
        raw_text_for_paging = ""

        if chromium_healthy:
            ch_page_html, ch_page_reason = fetch_chromium(
                page_url, timeout_ms=max(wait_sec, 25) * 1000, headless=headless
            )
            if ch_page_html:
                page_items = extract_listings_from_html_text(ch_page_html)
                raw_text_for_paging = ch_page_html
            else:
                print(f"    [FALLBACK] Sayfa {page_no} Chromium başarısız ({ch_page_reason}) -> PageSpeed JSON...")
                chromium_healthy = False

        if not page_items:
            psi_data = call_psi(page_url)
            if psi_data and isinstance(psi_data, dict) and "lighthouseResult" in psi_data:
                page_items = extract_psi_summaries_fn(psi_data) or {}
                raw_text_for_paging = json.dumps(psi_data, ensure_ascii=False)
            elif offset == 0 and selenium_store_fn is not None and extract_html_summaries_fn is not None:
                adv_html = out_dir / f"advisor_{adv_idx_label}_p1.html"
                try:
                    selenium_store_fn(
                        target_url=page_url,
                        out_html=str(adv_html),
                        wait_sec=wait_sec,
                        headless=headless,
                        stop_event=stop_event,
                    )
                    if adv_html.exists():
                        raw_text_for_paging = adv_html.read_text(encoding="utf-8", errors="ignore")
                        for s in extract_html_summaries_fn(adv_html):
                            page_items[s.listing_id] = s
                except BaseException as e:
                    print(f"    [WARN] Danışman fallback hatası: {e}")

        pages_crawled += 1
        discovered_offsets = extract_pagination_offsets_from_text(raw_text_for_paging, user_id=uid)
        for d_off in discovered_offsets:
            if d_off not in crawled_offsets and d_off not in pending_offsets and (d_off // 20) < page_limit:
                pending_offsets.append(d_off)

        new_adv_items = {lid: s for lid, s in page_items.items() if lid not in adv_items}
        print(
            f"    -> Sayfa {page_no}: {len(page_items)} ilan, "
            f"Yeni: {len(new_adv_items)} | Keşfedilen ek sayfalar: {discovered_offsets}"
        )

        for lid, s in new_adv_items.items():
            adv_items[lid] = s
            if lid not in global_items:
                global_items[lid] = s
            adv_listings_meta.append({
                "id": getattr(s, "listing_id", lid),
                "title": getattr(s, "title", ""),
                "url": getattr(s, "detail_url", ""),
                "thumb": getattr(s, "thumb_url", ""),
                "page": page_no,
                "advisor_user_id": uid,
            })

        next_off = offset + 20
        if len(new_adv_items) >= 15 and next_off not in crawled_offsets and next_off not in pending_offsets:
            if (next_off // 20) < page_limit:
                pending_offsets.append(next_off)

        pending_offsets.sort()
        if pending_offsets and delay_between_requests > 0:
            time.sleep(delay_between_requests)

    return adv_items, adv_listings_meta, pages_crawled, chromium_healthy


def normalize_office_ekibimiz_url(office_url: str) -> Tuple[str, str]:
    """
    Herhangi bir Sahibinden ofis/mağaza URL'sinden ofis kökünü ve `/ekibimiz` URL'sini üretir.
    Örn:
      https://coldwellbankervip.sahibinden.com
      -> ("https://coldwellbankervip.sahibinden.com", "https://coldwellbankervip.sahibinden.com/ekibimiz")
    """
    raw = (office_url or "").strip()
    if not raw:
        raise ValueError("Ofis URL'si boş olamaz.")
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw
    parts = urllib.parse.urlsplit(raw)
    origin = f"{parts.scheme}://{parts.netloc}"
    ekibimiz_url = f"{origin}/ekibimiz"
    return origin, ekibimiz_url


def build_advisor_paged_url(
    advisor_url: str,
    offset: int = 0,
    default_sorting: str = "storeShowcase",
) -> str:
    """
    Danışman `userId` URL'sini koruyarak `pagingOffset` parametresi ekler/günceller.
    offset=0 iken temiz 1. sayfa URL'si döner; offset>=20 iken pagingOffset=20,40... ekler.
    """
    parts = urllib.parse.urlsplit(advisor_url)
    qs = urllib.parse.parse_qs(parts.query, keep_blank_values=False)
    if offset > 0:
        qs["pagingOffset"] = [str(offset)]
        if "sorting" not in qs and default_sorting:
            qs["sorting"] = [default_sorting]
    else:
        qs.pop("pagingOffset", None)
    new_query = urllib.parse.urlencode(qs, doseq=True)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path or "/", new_query, ""))


def extract_userid_links_from_text(
    text: str,
    office_origin: str,
) -> List[Dict[str, Any]]:
    """
    PageSpeed JSON veya HTML metninden tüm tekil danışman `userId` linklerini çıkarır:
      1) Doğrudan `userId=<şifreli_id>` linkleri (HTML/JSON kaçışlı dahil)
      2) Profil fotoğrafı kuralı: `profile_<NUMARA>_` -> `https://<ofis>.sahibinden.com/?userId=<NUMARA>`
         (Sayısal ID de doğrudan aynı danışman portföy sayfasını açar!)
    """
    if not text:
        return []

    origin = office_origin.rstrip("/")
    cleaned = text.replace("\\u0026", "&").replace("\\u003d", "=").replace("\\/", "/")
    for _ in range(3):
        cleaned = html_lib.unescape(cleaned)

    advisors: List[Dict[str, Any]] = []
    seen = set()

    # 1) Profil fotoğrafındaki sayısal danışman ID'leri: profile_(\d{6,})_
    #    (PageSpeed JSON network-requests içinde tüm fotoğraflı danışmanlar buradan çıkar!)
    for m in re.finditer(r"profile_(\d{6,})_", cleaned):
        num_id = m.group(1).strip()
        if not num_id or num_id in seen:
            continue
        seen.add(num_id)

        w = cleaned[max(0, m.start() - 400): min(len(cleaned), m.end() + 200)]
        names = [
            a.strip()
            for a in re.findall(r'(?:alt|title)="([^"/]{4,40})"', w)
            if "bayt" not in a.lower() and "sahibinden" not in a.lower()
        ]
        m_cnt = re.search(r"(\d+)\s*[İiIı]lan[ıiIı]?\s*G[öo]ster", w)
        advisors.append({
            "user_id": num_id,
            "id_type": "numeric_profile",
            "name": names[0] if names else "",
            "url": f"{origin}/?userId={num_id}",
            "expected_count": int(m_cnt.group(1)) if m_cnt else 0,
        })

    # 2) Doğrudan href / JSON içindeki şifreli userId= linkleri
    pattern = re.compile(r"(?:\?|&|&amp;)userId=([A-Za-z0-9_\-]{10,64})")
    for m in pattern.finditer(cleaned):
        uid = m.group(1).strip()
        if not uid or uid in seen:
            continue
        seen.add(uid)

        ctx = cleaned[max(0, m.start() - 220): min(len(cleaned), m.end() + 220)]
        m_cnt = re.search(r"(\d+)\s*[İiIı]lan[ıiIı]?\s*G[öo]ster", ctx)
        advisors.append({
            "user_id": uid,
            "id_type": "encoded_href",
            "name": "",
            "url": f"{origin}/?userId={uid}",
            "expected_count": int(m_cnt.group(1)) if m_cnt else 0,
        })

    return advisors


def extract_pagination_offsets_from_text(
    text: str,
    user_id: Optional[str] = None,
    page_size: int = 20,
) -> List[int]:
    """
    Danışman sayfasının PageSpeed JSON veya HTML çıktısından 2., 3., 4... sayfa linklerini
    (`pagingOffset=20`, `pagingOffset=40`, vb.) ayıklar ve sıralı offset listesi döner.
    """
    if not text:
        return []

    cleaned = text.replace("\\u0026", "&").replace("\\u003d", "=").replace("\\/", "/")
    cleaned = html_lib.unescape(cleaned)

    offsets = set()

    # 1) Doğrudan pagingOffset=<sayı> linkleri
    for m in re.finditer(r"pagingOffset=(\d+)", cleaned):
        try:
            off = int(m.group(1))
            if off > 0 and off <= 2000:
                offsets.add(off)
        except ValueError:
            pass

    # 2) Sayfa numarası linkleri (ör. ?userId=XXX&page=2 veya >2</a> sayfalama barı)
    if user_id:
        for m in re.finditer(
            r"userId=" + re.escape(user_id) + r"[^\"'\s<>]{0,80}?pagingOffset=(\d+)",
            cleaned,
        ):
            try:
                off = int(m.group(1))
                if off > 0 and off <= 2000:
                    offsets.add(off)
            except ValueError:
                pass

    # 3) Toplam ilan sayısı ipucu (ör. "37 ilan bulundu") -> eksik ara offsetleri doldur
    m_total = re.search(r"(\d+)\s*(?:sonu[çc]|ilan\s+bulundu|adet\s+ilan)", cleaned, re.IGNORECASE)
    if m_total:
        try:
            total_est = int(m_total.group(1))
            if page_size < total_est <= 1000:
                for off in range(page_size, total_est, page_size):
                    offsets.add(off)
        except ValueError:
            pass

    return sorted(offsets)


def _render_office_links_html(report: Dict[str, Any], out_html: Path) -> Path:
    """Toplanan x danışman * y ilan linklerini şık, kopyalanabilir HTML raporu olarak yazar."""
    esc = html_lib.escape
    rows_html = []
    idx = 0
    for adv in report.get("advisors", []):
        uid = esc(adv.get("user_id", ""))
        adv_url = esc(adv.get("url", ""))
        pages_cnt = adv.get("pages_crawled", 0)
        for item in adv.get("listings", []):
            idx += 1
            lid = esc(str(item.get("id", "")))
            title = esc(str(item.get("title", "")))
            url = esc(str(item.get("url", "")))
            page_no = item.get("page", 1)
            rows_html.append(
                f"<tr>"
                f"<td>{idx}</td>"
                f"<td><a href='{adv_url}' target='_blank' class='mono'>{uid[:12]}…</a> <small>(S.{page_no}/{pages_cnt})</small></td>"
                f"<td class='mono'>{lid}</td>"
                f"<td>{title}</td>"
                f"<td><a href='{url}' target='_blank' class='btn-link'>İlanı Aç ↗</a></td>"
                f"</tr>"
            )

    all_urls_text = "\n".join(report.get("all_listing_urls", []))
    html_doc = f"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>NEXA.OS Ofis Ekibimiz İlan Linkleri ({report.get('total_listings', 0)} İlan)</title>
  <style>
    body {{ margin:0; padding:24px; background:#060a13; color:#f8fafc; font-family:Inter,system-ui,sans-serif; }}
    .wrap {{ max-width:1200px; margin:0 auto; }}
    .head {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:14px; margin-bottom:20px; padding:20px; border-radius:16px; background:#0d1628; border:1px solid rgba(201,164,92,0.35); }}
    h1 {{ margin:0; font-size:22px; color:#ead7ad; }}
    .stats {{ display:flex; gap:16px; flex-wrap:wrap; font-size:13px; color:#cbd5e1; }}
    .stats strong {{ color:#ead7ad; font-size:16px; }}
    .btn {{ background:linear-gradient(135deg,#ead7ad,#c9a45c); color:#060a13; border:none; padding:10px 16px; border-radius:10px; font-weight:700; cursor:pointer; }}
    .box {{ background:#0b1324; border:1px solid rgba(255,255,255,0.08); border-radius:14px; padding:14px; margin-bottom:18px; }}
    textarea {{ width:100%; height:140px; background:#050811; color:#cbd5e1; border:1px solid rgba(201,164,92,0.28); border-radius:10px; padding:10px; font-family:monospace; font-size:12px; box-sizing:border-box; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th, td {{ padding:10px 12px; border-bottom:1px solid rgba(255,255,255,0.07); text-align:left; }}
    th {{ color:#c9a45c; font-size:11.5px; text-transform:uppercase; letter-spacing:0.06em; }}
    a {{ color:#ead7ad; text-decoration:none; }}
    .btn-link {{ padding:4px 10px; border-radius:8px; background:rgba(201,164,92,0.16); border:1px solid rgba(201,164,92,0.4); font-size:12px; white-space:nowrap; }}
    .mono {{ font-family:monospace; font-size:12px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="head">
      <div>
        <h1>NEXA.OS — Ofis / Ekibimiz Tüm İlan Linkleri</h1>
        <div class="stats">
          <span>Ofis: <strong>{esc(report.get('ekibimiz_url', ''))}</strong></span>
          <span>Danışman (x): <strong>{report.get('total_advisors', 0)}</strong></span>
          <span>Toplam İlan (x×y): <strong>{report.get('total_listings', 0)}</strong></span>
        </div>
      </div>
      <button class="btn" onclick="navigator.clipboard.writeText(document.getElementById('allUrls').value); this.textContent='Kopyalandı ✓'">Tüm Linkleri Kopyala</button>
    </div>

    <div class="box">
      <div style="font-size:12px;color:#94a3b8;margin-bottom:8px;">Tüm Tekil İlan Linkleri ({report.get('total_listings', 0)} adet):</div>
      <textarea id="allUrls" readonly>{esc(all_urls_text)}</textarea>
    </div>

    <div class="box" style="overflow-x:auto;">
      <table>
        <thead>
          <tr><th>#</th><th>Danışman userId</th><th>İlan ID</th><th>Başlık</th><th>Link</th></tr>
        </thead>
        <tbody>
          {''.join(rows_html) if rows_html else '<tr><td colspan="5" style="color:#94a3b8;">İlan linki bulunamadı.</td></tr>'}
        </tbody>
      </table>
    </div>
  </div>
</body>
</html>
"""
    out_html.write_text(html_doc, encoding="utf-8")
    return out_html


def crawl_office_ekibimiz(
    office_url: str,
    out_dir: Path,
    psi_fetch_fn: Callable[[str, int], Optional[dict]],
    extract_psi_summaries_fn: Callable[[dict], Dict[str, Any]],
    selenium_store_fn: Optional[Callable[..., Path]] = None,
    extract_html_summaries_fn: Optional[Callable[[Path], List[Any]]] = None,
    wait_sec: int = 50,
    headless: bool = True,
    max_pages_per_advisor: int = 10,
    max_advisors: int = 0,
    include_unmatched_store_pass: bool = True,
    auto_recover_photoless_advisors: bool = True,
    max_photoless_probes: int = 12,
    use_office_cache: bool = True,
    prefer_chromium: bool = True,
    chromium_fetch_fn: Optional[Callable[..., Tuple[Optional[str], str]]] = None,
    delay_between_requests: float = 1.0,
    stop_event=None,
) -> Tuple[Path, List[Any], Dict[str, Any]]:
    """
    Ofis linki -> /ekibimiz (1. Chromium, olmazsa PageSpeed JSON fallback) -> x adet userId
    -> her userId için Sayfa 1, 2, 3... (1. Chromium, olmazsa PageSpeed JSON fallback)
    -> tüm x*y ilan linkleri.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    origin, ekibimiz_url = normalize_office_ekibimiz_url(office_url)
    fetch_chromium = chromium_fetch_fn or _try_chromium_fetch_html

    print("=" * 72)
    print("  NEXA.OS OFİS / EKİBİMİZ TARAYICI (Chromium -> PageSpeed Fallback)")
    print("=" * 72)
    print(f"  Ofis Kökü    : {origin}")
    print(f"  Ekibimiz URL : {ekibimiz_url}")
    print(f"  Maks Sayfa/D : {max_pages_per_advisor if max_pages_per_advisor > 0 else 'Sınırsız'}")

    # ── FAZ 1: /ekibimiz -> 1. Chromium, olmazsa PageSpeed JSON Fallback ─────
    advisors: List[Dict[str, Any]] = []
    phase1_method = "none"
    chromium_healthy = bool(prefer_chromium)

    def _call_psi(u: str) -> Optional[dict]:
        try:
            return psi_fetch_fn(
                u,
                max(wait_sec, 60),
                categories=["performance", "seo", "accessibility", "best-practices"],
                strategy="desktop",
            )
        except TypeError:
            return psi_fetch_fn(u, max(wait_sec, 60))

    if prefer_chromium:
        print("\n[FAZ 1] /ekibimiz sayfası önce Chromium ile deneniyor...")
        ch_html, ch_reason = fetch_chromium(ekibimiz_url, timeout_ms=max(wait_sec, 25) * 1000, headless=headless)
        if ch_html:
            advisors = extract_userid_links_from_text(ch_html, origin)
            if advisors:
                phase1_method = "chromium"
                (out_dir / "ekibimiz_chromium.html").write_text(ch_html, encoding="utf-8")
                print(f"  ✓ Chromium başarılı: {len(advisors)} danışman userId linki bulundu.")
            else:
                chromium_healthy = False
                print("  [FALLBACK] Chromium HTML içinde userId bulunamadı -> PageSpeed JSON'a geçiliyor...")
        else:
            chromium_healthy = False
            print(f"  [FALLBACK] Chromium alınamadı ({ch_reason}) -> PageSpeed JSON metoduna geçiliyor...")

    if not advisors:
        print("\n[FAZ 1 — FALLBACK] /ekibimiz PageSpeed (4 kategori) ile taranıyor...")
        ekib_psi = _call_psi(ekibimiz_url)
        if ekib_psi and isinstance(ekib_psi, dict):
            ekib_text = json.dumps(ekib_psi, ensure_ascii=False)
            advisors = extract_userid_links_from_text(ekib_text, origin)
            if advisors:
                phase1_method = "pagespeed_json"
            (out_dir / "ekibimiz_psi.json").write_text(ekib_text, encoding="utf-8")
            print(f"  -> PageSpeed JSON'dan {len(advisors)} danışman userId linki bulundu.")

    # Selenium PageSpeed fallback (PSI API kota/boş dönerse)
    if not advisors and selenium_store_fn is not None:
        print("  [FALLBACK] /ekibimiz için Selenium PageSpeed deneniyor...")
        ekib_html = out_dir / "ekibimiz_pagespeed.html"
        try:
            selenium_store_fn(
                target_url=ekibimiz_url,
                out_html=str(ekib_html),
                wait_sec=wait_sec,
                headless=headless,
                stop_event=stop_event,
            )
            if ekib_html.exists():
                advisors = extract_userid_links_from_text(
                    ekib_html.read_text(encoding="utf-8", errors="ignore"),
                    origin,
                )
                print(f"  -> Selenium PageSpeed HTML'den {len(advisors)} danışman userId linki bulundu.")
        except BaseException as e:
            print(f"  [WARN] /ekibimiz Selenium fallback hatası: {e}")

    # Ofis kalıcı önbelleğindeki bilinen danışmanları (fotoğrafsızlar dahil) otomatik birleştir
    if use_office_cache:
        cached_advs = load_office_advisor_cache(origin)
        if cached_advs:
            existing_uids = {a["user_id"] for a in advisors}
            merged_added = 0
            for ca in cached_advs:
                if ca["user_id"] not in existing_uids:
                    advisors.append(ca)
                    existing_uids.add(ca["user_id"])
                    merged_added += 1
            if merged_added:
                print(f"  ✓ Ofis önbelleğinden +{merged_added} bilinen danışman otomatik birleştirildi.")

    if max_advisors and max_advisors > 0:
        advisors = advisors[:max_advisors]
        print(f"  ℹ Danışman limiti uygulandı: ilk {len(advisors)} danışman taranacak.")

    print(f"\n[FAZ 1 TAMAM] Toplam taranacak danışman (x): {len(advisors)}")

    # ── FAZ 2: Her userId -> Sayfa 1, 2, 3... -> İlan Linklerini Topla ────────
    global_items: Dict[str, Any] = {}
    advisors_report: List[Dict[str, Any]] = []
    known_uids = {a["user_id"] for a in advisors}
    page_limit = max_pages_per_advisor if max_pages_per_advisor > 0 else 50

    for adv_idx, adv in enumerate(advisors, 1):
        if stop_event and stop_event.is_set():
            print("  [DURDURULDU] Kullanıcı işlemi durdurdu.")
            break

        uid = adv["user_id"]
        adv_url = adv["url"]
        print(f"\n[DANIŞMAN {adv_idx}/{len(advisors)}] userId={uid}")
        print(f"  URL: {adv_url}")

        adv_items, adv_listings_meta, pages_crawled, chromium_healthy = _crawl_single_advisor_pages(
            adv=adv,
            adv_idx_label=str(adv_idx),
            out_dir=out_dir,
            page_limit=page_limit,
            wait_sec=wait_sec,
            headless=headless,
            chromium_healthy=chromium_healthy,
            fetch_chromium=fetch_chromium,
            call_psi=_call_psi,
            extract_psi_summaries_fn=extract_psi_summaries_fn,
            selenium_store_fn=selenium_store_fn,
            extract_html_summaries_fn=extract_html_summaries_fn,
            global_items=global_items,
            delay_between_requests=delay_between_requests,
            stop_event=stop_event,
        )

        # Aynı danışman hem sayısal (profile_NUMARA_) hem şifreli userId ile geldiyse tekilleştir
        adv_id_set = set(adv_items.keys())
        is_alias_duplicate = (
            bool(adv_id_set)
            and adv.get("id_type") in ("encoded_href", "cached_verified")
            and any(adv_id_set.issubset({it["id"] for it in prev["listings"]}) for prev in advisors_report if prev["listings"])
        )
        if is_alias_duplicate:
            print(f"  ℹ Danışman {adv_idx}/{len(advisors)} ({uid}) önceki ID ile aynı portföy — mükerrer elendi.")
            continue

        advisors_report.append({
            "user_id": uid,
            "id_type": adv.get("id_type", "encoded_href"),
            "name": adv.get("name", ""),
            "url": adv_url,
            "expected_count": adv.get("expected_count", 0),
            "pages_crawled": pages_crawled,
            "listings_found": len(adv_items),
            "listings": adv_listings_meta,
        })
        print(
            f"  ✓ Danışman {adv_idx}/{len(advisors)} tamamlandı: "
            f"{len(adv_items)} ilan ({pages_crawled} sayfa). Genel Toplam: {len(global_items)} ilan."
        )

    # ── FAZ 2.5: Fotoğrafsız / Eşleşmeyen Danışmanlar İçin Mağaza Kökü Fark Taraması ──
    unmatched_meta: List[Dict[str, Any]] = []
    store_pages_crawled = 0
    if include_unmatched_store_pass and not (stop_event and stop_event.is_set()):
        print("\n[FAZ 2.5] Fotoğrafsız danışman ilanları için ofis mağaza kökü fark taraması...")
        for p_idx in range(page_limit):
            if stop_event and stop_event.is_set():
                break
            off = p_idx * 20
            s_url = build_advisor_paged_url(f"{origin}/", off)
            s_psi = _call_psi(s_url)
            if not s_psi or not isinstance(s_psi, dict) or "lighthouseResult" not in s_psi:
                break
            store_pages_crawled += 1
            s_items = extract_psi_summaries_fn(s_psi) or {}
            if not s_items:
                break
            new_unmatched = 0
            for lid, s in s_items.items():
                if lid not in global_items:
                    global_items[lid] = s
                    new_unmatched += 1
                    unmatched_meta.append({
                        "id": getattr(s, "listing_id", lid),
                        "title": getattr(s, "title", ""),
                        "url": getattr(s, "detail_url", ""),
                        "thumb": getattr(s, "thumb_url", ""),
                        "page": p_idx + 1,
                        "advisor_user_id": "unmatched_store_root",
                    })
            print(f"    [Mağaza Sayfa {p_idx + 1}] {len(s_items)} ilan görüldü, {new_unmatched} yeni (eşleşmeyen) eklendi.")
            if len(s_items) < 15:
                break
            if delay_between_requests > 0:
                time.sleep(delay_between_requests)

    # ── FAZ 2.6: Otonom Fotoğrafsız Danışman Kurtarma (Detay PageSpeed -> Yeni userId -> Tam Tarama) ──
    if auto_recover_photoless_advisors and unmatched_meta and not (stop_event and stop_event.is_set()):
        print(f"\n[FAZ 2.6] Otonom fotoğrafsız danışman kurtarma başlıyor ({len(unmatched_meta)} eşleşmeyen ilan)...")
        remaining_unmatched = {it["id"]: it for it in unmatched_meta}
        probes_done = 0
        recovered_count = 0

        while remaining_unmatched and probes_done < max_photoless_probes:
            if stop_event and stop_event.is_set():
                break
            sample_lid, sample_item = next(iter(remaining_unmatched.items()))
            sample_url = sample_item.get("url", "")
            probes_done += 1
            if not sample_url:
                remaining_unmatched.pop(sample_lid, None)
                continue

            print(f"    [Probe {probes_done}/{max_photoless_probes}] İlan #{sample_lid} detayından danışman userId aranıyor...")
            det_psi = _call_psi(sample_url)
            found_new_adv = None
            if det_psi and isinstance(det_psi, dict):
                det_text = json.dumps(det_psi, ensure_ascii=False)
                cands = extract_userid_links_from_text(det_text, origin)
                for c in cands:
                    if c["user_id"] not in known_uids:
                        found_new_adv = c
                        found_new_adv["id_type"] = "auto_recovered_from_detail"
                        break

            if found_new_adv:
                new_uid = found_new_adv["user_id"]
                known_uids.add(new_uid)
                recovered_count += 1
                print(f"    ✓ YENİ FOTOĞRAFSIZ DANIŞMAN KEŞFEDİLDİ: userId={new_uid} -> tüm sayfaları taranıyor!")
                rec_items, rec_meta, rec_pages, chromium_healthy = _crawl_single_advisor_pages(
                    adv=found_new_adv,
                    adv_idx_label=f"rec_{recovered_count}",
                    out_dir=out_dir,
                    page_limit=page_limit,
                    wait_sec=wait_sec,
                    headless=headless,
                    chromium_healthy=chromium_healthy,
                    fetch_chromium=fetch_chromium,
                    call_psi=_call_psi,
                    extract_psi_summaries_fn=extract_psi_summaries_fn,
                    selenium_store_fn=selenium_store_fn,
                    extract_html_summaries_fn=extract_html_summaries_fn,
                    global_items=global_items,
                    delay_between_requests=delay_between_requests,
                    stop_event=stop_event,
                )
                advisors_report.append({
                    "user_id": new_uid,
                    "id_type": "auto_recovered_from_detail",
                    "name": found_new_adv.get("name", ""),
                    "url": found_new_adv["url"],
                    "expected_count": len(rec_items),
                    "pages_crawled": rec_pages,
                    "listings_found": len(rec_items),
                    "listings": rec_meta,
                })
                # Bu danışmanın tüm ilanlarını unmatched havuzundan anında düş!
                for rlid in list(rec_items.keys()) + [sample_lid]:
                    remaining_unmatched.pop(rlid, None)
                print(f"    ✓ Danışman {new_uid} eklendi ({len(rec_items)} ilan). Kalan eşleşmeyen: {len(remaining_unmatched)}")
            else:
                # Bu ilandan userId çıkmadıysa bir sonrakine geç (ilan yine de unmatched'da korunur)
                remaining_unmatched.pop(sample_lid, None)

        # Hâlâ hiçbir danışmana bağlanamayan ilanlar varsa unmatched grubu olarak sakla
        attributed_ids = {it["id"] for a in advisors_report for it in a.get("listings", [])}
        still_unmatched = [it for it in unmatched_meta if it["id"] not in attributed_ids]
        unmatched_meta = still_unmatched

    if unmatched_meta:
        advisors_report.append({
            "user_id": "unmatched_store_root",
            "id_type": "store_delta",
            "name": "Fotoğrafsız / Diğer Danışmanlar (Mağaza Farkı)",
            "url": f"{origin}/",
            "expected_count": len(unmatched_meta),
            "pages_crawled": store_pages_crawled,
            "listings_found": len(unmatched_meta),
            "listings": unmatched_meta,
        })
        print(f"  ✓ Mağaza fark grubu kaydedildi: {len(unmatched_meta)} ek ilan.")

    # Keşfedilen tüm gerçek danışmanları bir sonraki tarama için kalıcı önbelleğe kaydet
    if use_office_cache and advisors_report:
        real_advs = [a for a in advisors_report if a.get("user_id") != "unmatched_store_root"]
        if real_advs:
            cache_fp = save_office_advisor_cache(origin, real_advs)
            print(f"  ✓ Ofis danışman önbelleği güncellendi ({len(real_advs)} danışman): {cache_fp}")

    summary_list = list(global_items.values())
    all_listing_urls = [getattr(s, "detail_url", "") for s in summary_list if getattr(s, "detail_url", "")]

    real_advisor_count = len([a for a in advisors_report if a.get("user_id") != "unmatched_store_root"])
    report = {
        "office_origin": origin,
        "ekibimiz_url": ekibimiz_url,
        "phase1_method": phase1_method,
        "total_advisors": real_advisor_count or len(advisors),
        "total_listings": len(summary_list),
        "all_listing_urls": all_listing_urls,
        "advisors": advisors_report,
    }

    json_path = out_dir / "office_team_listings.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "office_all_listing_links.txt").write_text("\n".join(all_listing_urls), encoding="utf-8")
    _render_office_links_html(report, out_dir / "office_links_report.html")

    print("\n" + "=" * 72)
    print(f"  TAMAMLANDI: {len(advisors)} Danışman -> {len(summary_list)} Tekil İlan Linki")
    print(f"  JSON : {json_path}")
    print(f"  HTML : {out_dir / 'office_links_report.html'}")
    print("=" * 72)

    return json_path, summary_list, report


if __name__ == "__main__":
    import argparse
    import app as nexa_app  # type: ignore

    parser = argparse.ArgumentParser(description="NEXA.OS Ofis /ekibimiz -> userId -> x*y İlan Link Tarayıcı")
    parser.add_argument("office_url", help="Örn: https://coldwellbankervip.sahibinden.com/ekibimiz")
    parser.add_argument("--out", default="jobs/office_cli_run", help="Çıktı klasörü")
    parser.add_argument("--max-pages", type=int, default=10, help="Danışman başına maks sayfa (0 = sınırsız)")
    parser.add_argument("--max-advisors", type=int, default=0, help="Maks danışman sayısı (0 = tümü)")
    parser.add_argument("--wait", type=int, default=50, help="PageSpeed timeout (sn)")
    args = parser.parse_args()

    crawl_office_ekibimiz(
        office_url=args.office_url,
        out_dir=Path(args.out),
        psi_fetch_fn=nexa_app._psi_api_fetch,
        extract_psi_summaries_fn=nexa_app._extract_psi_summaries,
        selenium_store_fn=nexa_app.step1_pagespeed_store,
        extract_html_summaries_fn=nexa_app.step2_extract_summaries,
        wait_sec=args.wait,
        max_pages_per_advisor=args.max_pages,
        max_advisors=args.max_advisors,
    )
