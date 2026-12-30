"""
NEXA Studio Exporter (1-Click Corporate XLSX, Turkish PDF & Interactive HTML)
=============================================================================
Converts any NEXA.OS office crawl output (`office_team_listings.json`) into
executive-ready deliverables on demand.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List


def _extract_lid(url: str) -> str:
    m = re.search(r"(\d{7,12})/detay", str(url or ""))
    return m.group(1) if m else ""


def _flatten_report(rep: Dict[str, Any]) -> Dict[str, Any]:
    advisors = rep.get("advisors") or []
    rows: List[Dict[str, Any]] = []
    adv_rows: List[Dict[str, Any]] = []
    seen = set()

    for idx, adv in enumerate(advisors, 1):
        uid = str(adv.get("user_id") or "")
        name = str(adv.get("name") or uid or f"Danışman {idx}")
        url = str(adv.get("url") or "")
        raw_list = adv.get("listings") or adv.get("listing_urls") or []
        adv_rows.append({
            "no": idx,
            "user_id": uid,
            "name": "Mağaza Delta (Eşleşmeyen)" if uid == "unmatched_store_root" else name,
            "pages": int(adv.get("pages_crawled") or 1),
            "count": int(adv.get("listings_found") or len(raw_list)),
            "url": url,
        })
        for item in raw_list:
            u = item.get("url", "") if isinstance(item, dict) else str(item)
            if not u or u in seen:
                continue
            seen.add(u)
            rows.append({
                "no": len(rows) + 1,
                "ilan_no": _extract_lid(u),
                "danisman": "Mağaza Delta" if uid == "unmatched_store_root" else name,
                "user_id": uid,
                "baslik": item.get("title", "") if isinstance(item, dict) else "",
                "fiyat": item.get("price", "") if isinstance(item, dict) else "",
                "url": u,
            })

    # Include any remaining all_listing_urls
    for u in rep.get("all_listing_urls") or []:
        u_s = str(u)
        if u_s and u_s not in seen:
            seen.add(u_s)
            rows.append({
                "no": len(rows) + 1,
                "ilan_no": _extract_lid(u_s),
                "danisman": "-",
                "user_id": "-",
                "baslik": "",
                "fiyat": "",
                "url": u_s,
            })

    return {
        "office_origin": rep.get("office_origin") or "NEXA.OS Ofis",
        "ekibimiz_url": rep.get("ekibimiz_url") or "",
        "phase1_method": rep.get("phase1_method") or "hybrid",
        "total_advisors": int(rep.get("total_advisors") or len(adv_rows)),
        "total_listings": int(rep.get("total_listings") or len(rows)),
        "advisors": adv_rows,
        "listings": rows,
        "generated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
    }


def export_office_xlsx(json_path: Path, out_path: Path) -> Path:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    rep = json.loads(json_path.read_text(encoding="utf-8"))
    flat = _flatten_report(rep)

    wb = openpyxl.Workbook()
    NAVY, GOLD, ALT, BD = "0F172A", "C5A059", "F1F5F9", "CBD5E1"
    thin = Border(left=Side(style="thin", color=BD), right=Side(style="thin", color=BD),
                  top=Side(style="thin", color=BD), bottom=Side(style="thin", color=BD))
    h_fill = PatternFill("solid", fgColor=NAVY)
    g_fill = PatternFill("solid", fgColor=GOLD)
    a_fill = PatternFill("solid", fgColor=ALT)
    h_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    b_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
    r_font = Font(name="Calibri", size=10, color="1E293B")
    l_font = Font(name="Calibri", size=10, color="1D4ED8", underline="single")

    ws1 = wb.active
    ws1.title = "Özet & KPI"
    ws1.merge_cells("A1:D1")
    ws1["A1"] = f"NEXA.OS OFİS PORTFÖY RAPORU — {flat['office_origin']}"
    ws1["A1"].font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    ws1["A1"].fill = h_fill
    ws1.row_dimensions[1].height = 32

    ws1.merge_cells("A2:D2")
    ws1["A2"] = f"Kaynak: {flat['ekibimiz_url']} | Metot: {flat['phase1_method']} | Tarih: {flat['generated_at']}"
    ws1["A2"].fill = g_fill
    ws1["A2"].font = b_font
    ws1.row_dimensions[2].height = 22

    for r_i, (k, v) in enumerate([
        ("Ofis Adresi", flat["office_origin"]),
        ("Faz 1 Çıkarım Metodu", flat["phase1_method"]),
        ("Taranan Danışman / Grup", flat["total_advisors"]),
        ("Toplam Tekil İlan Linki", flat["total_listings"]),
    ], start=4):
        ws1.cell(r_i, 1, k).font = b_font
        ws1.cell(r_i, 2, v).font = r_font
        for c_i in (1, 2):
            ws1.cell(r_i, c_i).border = thin
    ws1.column_dimensions["A"].width = 28
    ws1.column_dimensions["B"].width = 48

    ws2 = wb.create_sheet("Danışmanlar")
    ws2.freeze_panes = "A2"
    for c_i, h in enumerate(["#", "Danışman / ID", "Sayfa", "İlan Sayısı", "Portföy Linki"], 1):
        c = ws2.cell(1, c_i, h); c.fill = h_fill; c.font = h_font; c.border = thin
    for r_i, a in enumerate(flat["advisors"], 2):
        vals = [a["no"], a["name"], a["pages"], a["count"], a["url"]]
        for c_i, v in enumerate(vals, 1):
            c = ws2.cell(r_i, c_i, v); c.border = thin; c.font = b_font if c_i == 2 else r_font
            if r_i % 2 == 1: c.fill = a_fill
            if c_i == 5 and v.startswith("http"):
                c.hyperlink = v; c.value = "Portföyü Aç"; c.font = l_font
    for c_i, w in enumerate([6, 30, 10, 13, 18], 1):
        ws2.column_dimensions[get_column_letter(c_i)].width = w

    ws3 = wb.create_sheet(f"Tüm İlanlar ({len(flat['listings'])})")
    ws3.freeze_panes = "A2"
    ws3.auto_filter.ref = f"A1:F{len(flat['listings'])+1}"
    for c_i, h in enumerate(["#", "İlan No", "Danışman / ID", "Başlık", "Fiyat", "İlan Linki"], 1):
        c = ws3.cell(1, c_i, h); c.fill = h_fill; c.font = h_font; c.border = thin
    for r_i, it in enumerate(flat["listings"], 2):
        vals = [it["no"], it["ilan_no"], it["danisman"], it["baslik"] or "-", it["fiyat"] or "-", it["url"]]
        for c_i, v in enumerate(vals, 1):
            c = ws3.cell(r_i, c_i, v); c.border = thin; c.font = r_font
            if r_i % 2 == 1: c.fill = a_fill
            if c_i == 6 and str(v).startswith("http"):
                c.hyperlink = v; c.value = f"İlanı Aç ({it['ilan_no'] or r_i-1})"; c.font = l_font
    for c_i, w in enumerate([6, 14, 24, 48, 18, 22], 1):
        ws3.column_dimensions[get_column_letter(c_i)].width = w

    wb.save(out_path)
    return out_path


def export_office_pdf(json_path: Path, out_path: Path) -> Path:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    rep = json.loads(json_path.read_text(encoding="utf-8"))
    flat = _flatten_report(rep)

    FR, FB = "Helvetica", "Helvetica-Bold"
    if Path(r"C:/Windows/Fonts/arial.ttf").exists():
        try:
            pdfmetrics.registerFont(TTFont("ArialTR", r"C:/Windows/Fonts/arial.ttf"))
            pdfmetrics.registerFont(TTFont("ArialTR-Bold", r"C:/Windows/Fonts/arialbd.ttf"))
            FR, FB = "ArialTR", "ArialTR-Bold"
        except Exception:
            pass

    doc = SimpleDocTemplate(str(out_path), pagesize=A4, leftMargin=14*mm, rightMargin=14*mm, topMargin=14*mm, bottomMargin=14*mm)
    s_t = ParagraphStyle("T", fontName=FB, fontSize=14, leading=18, textColor=colors.white)
    s_s = ParagraphStyle("S", fontName=FR, fontSize=8.5, leading=12, textColor=colors.HexColor("#E2E8F0"))
    s_h = ParagraphStyle("H", fontName=FB, fontSize=11, leading=14, textColor=colors.HexColor("#0F172A"), spaceBefore=9, spaceAfter=4)
    s_c = ParagraphStyle("C", fontName=FR, fontSize=7.5, leading=10, textColor=colors.HexColor("#1E293B"))

    story = []
    bn = Table([
        [Paragraph(f"NEXA.OS OFİS PORTFÖY DOSYASI — {flat['office_origin']}", s_t)],
        [Paragraph(f"Metot: {flat['phase1_method']} | Danışman: {flat['total_advisors']} | Toplam İlan: {flat['total_listings']} | {flat['generated_at']}", s_s)],
    ], colWidths=[182*mm])
    bn.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#0F172A")),
        ("TOPPADDING", (0, 0), (-1, 0), 9),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 9),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("LINEBELOW", (0, 1), (-1, 1), 2.5, colors.HexColor("#C5A059")),
    ]))
    story.append(bn)
    story.append(Spacer(1, 5*mm))

    story.append(Paragraph("1. Danışman / Portföy Dağılımı", s_h))
    atd = [["#", "Danışman / ID", "Sayfa", "İlan", "URL"]]
    for a in flat["advisors"][:40]:
        atd.append([str(a["no"]), Paragraph(a["name"], s_c), str(a["pages"]), str(a["count"]), Paragraph(a["url"][:58], s_c)])
    at = Table(atd, colWidths=[8*mm, 44*mm, 14*mm, 14*mm, 102*mm], repeatRows=1)
    at.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), FB),
        ("FONTNAME", (0, 1), (-1, -1), FR),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
    ]))
    story.append(at)

    story.append(Paragraph(f"2. İlk 60 İlan Linki (Toplam {flat['total_listings']})", s_h))
    ltd = [["#", "İlan No", "Danışman", "Link"]]
    for it in flat["listings"][:60]:
        ltd.append([str(it["no"]), it["ilan_no"] or "-", Paragraph(it["danisman"][:26], s_c), Paragraph(it["url"][:78], s_c)])
    lt = Table(ltd, colWidths=[8*mm, 24*mm, 38*mm, 112*mm], repeatRows=1)
    lt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#C5A059")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
        ("FONTNAME", (0, 0), (-1, 0), FB),
        ("FONTNAME", (0, 1), (-1, -1), FR),
        ("FONTSIZE", (0, 0), (-1, -1), 7.2),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
    ]))
    story.append(lt)
    doc.build(story)
    return out_path
