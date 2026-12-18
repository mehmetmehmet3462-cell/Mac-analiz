import os
import time
import requests
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse

app = FastAPI(title="Maç Analiz v2")

API_KEY = os.getenv("FOOTBALL_DATA_API_KEY", "")
BASE_URL = "https://api.football-data.org/v4"
HEADERS = {"X-Auth-Token": API_KEY} if API_KEY else {}

LIGLER_TR = {
    "SA": "İtalya Serie A",
    "PL": "İngiltere Premier Ligi",
    "PD": "İspanya La Liga",
    "BL1": "Almanya Bundesliga",
    "FL1": "Fransa Ligue 1",
    "DED": "Hollanda Eredivisie",
    "PPL": "Portekiz Primeira Liga",
    "ELC": "İngiltere Championship",
    "CL": "UEFA Şampiyonlar Ligi",
}

CACHE = {}
CACHE_TTL = 300


def api_cek(yol: str):
    simdi = time.time()
    kayit = CACHE.get(yol)
    if kayit and (simdi - kayit["ts"]) < CACHE_TTL:
        return kayit["data"]

    r = requests.get(f"{BASE_URL}{yol}", headers=HEADERS, timeout=15)
    if r.status_code == 429:
        raise RuntimeError("API HTTP 429: Dakikalık kota doldu, 60 sn bekle.")
    r.raise_for_status()
    veri = r.json()
    CACHE[yol] = {"ts": simdi, "veri": veri}
    return veri


def kural_analiz(ev: dict, dep: dict):
    # 1) Bol gol & KG Var (tek taraflı veya çift taraflı: G-B >= 3 VE M-B >= 3)
    ev_bol = (ev["g"] - ev["b"] >= 3) and (ev["m"] - ev["b"] >= 3)
    dep_bol = (dep["g"] - dep["b"] >= 3) and (dep["m"] - dep["b"] >= 3)

    if ev_bol and dep_bol:
        gol_uyari = ("Çift Taraflı Bol Gollü & Karşılıklı Gol Var (KG Var)", "#16a34a", "rgba(22,163,74,.18)")
    elif ev_bol or dep_bol:
        gol_uyari = ("Tek Taraflı Bol Gollü & Karşılıklı Gol Var (KG Var)", "#0ea5e9", "rgba(14,165,233,.18)")
    else:
        gol_uyari = ("Standart Gol Beklentisi (KG Var Kuralı Yok)", "#64748b", "rgba(100,116,139,.15)")

    # 2) Galibiyet seçimi: G fazla, M az, GF fazla; istisna: G fazla & M az ama GF azsa ve sıra 1-4 ise
    def aday_mi(ben: dict, rakip: dict) -> bool:
        g_m_uygun = (ben["g"] > rakip["g"]) and (ben["m"] < rakip["m"])
        if not g_m_uygun:
            return False
        if ben["gf"] >= rakip["gf"]:
            return True
        return ben["sira"] in (1, 2, 3, 4)

    ev_sec = aday_mi(ev, dep)
    dep_sec = aday_mi(dep, ev)

    if ev_sec and not dep_sec:
        kazanan = f"MS: {ev['ad']} (Kural + İstisna Kontrolü)"
    elif dep_sec and not ev_sec:
        kazanan = f"MS: {dep['ad']} (Kural + İstisna Kontrolü)"
    else:
        kazanan = "Net Galibiyet Kuralı Oluşmadı (Dikkatli Değerlendir)"

    return gol_uyari, kazanan


def puan_tablosunu_coz(standings_data: dict):
    harita = {}
    for blok in standings_data.get("standings", []):
        if blok.get("type") == "TOTAL":
            for satir in blok.get("table", []):
                takim = satir.get("team", {})
                ad = takim.get("name", "")
                harita[ad.lower()] = {
                    "ad": ad,
                    "sira": satir.get("position", 99),
                    "g": satir.get("won", 0),
                    "b": satir.get("draw", 0),
                    "m": satir.get("lost", 0),
                    "gf": satir.get("goalsFor", 0),
                }
    return harita


def takim_bul(harita: dict, isim: str):
    q = isim.lower().strip()
    for k, v in harita.items():
        if q in k or k in q:
            return v
    return {"ad": isim, "sira": 99, "g": 0, "b": 0, "m": 0, "gf": 0}


@app.get("/", response_class=HTMLResponse)
def ana_sayfa(
    lig: str = Query("SA"),
    tarih: str = Query("2026-12-18"),
    ev: str = Query(""),
    dep: str = Query(""),
):
    kod = lig.strip().upper()
    opsiyonlar = "".join(
        f'<option value="{k}" {"selected" if k == kod else ""}>{v} ({k})</option>'
        for k, v in LIGLER_TR.items()
    )

    kartlar_html = ""
    hata_html = ""

    if ev.strip() and dep.strip():
        try:
            mac_veri = api_cek(f"/competitions/{kod}/matches?dateFrom={tarih}&dateTo={tarih}")
            puan_veri = api_cek(f"/competitions/{kod}/standings")
            harita = puan_tablosunu_coz(puan_veri)

            ev_stats = takim_bul(harita, ev)
            dep_stats = takim_bul(harita, dep)
            (gol_metin, renk, bg), kazanan = kural_analiz(ev_stats, dep_stats)

            kartlar_html = f"""
            <div class="card" style="border-color:{renk};background:{bg}">
              <div class="badge" style="background:{renk}">{gol_metin}</div>
              <h2 style="margin:12px 0 6px">{ev_stats['ad']} vs {dep_stats['ad']}</h2>
              <div class="sub">{LIGLER_TR.get(kod, kod)} • {tarih}</div>
              <div class="karar">🎯 {kazanan}</div>
              <div class="grid">
                <div class="box">
                  <b>{ev_stats['ad']}</b><br/>
                  Sıra: #{ev_stats['sira']} | G:{ev_stats['g']} B:{ev_stats['b']} M:{ev_stats['m']} | AG:{ev_stats['gf']}
                </div>
                <div class="box">
                  <b>{dep_stats['ad']}</b><br/>
                  Sıra: #{dep_stats['sira']} | G:{dep_stats['g']} B:{dep_stats['b']} M:{dep_stats['m']} | AG:{dep_stats['gf']}
                </div>
              </div>
            </div>
            """
        except Exception as e:
            hata_html = f'<div class="err">⚠️ {e}</div>'

    return f"""
    <!doctype html>
    <html lang="tr">
    <head>
      <meta charset="utf-8" />
      <meta name="viewport" content="width=device-width,initial-scale=1" />
      <title>Maç Analiz v2</title>
      <style>
        body{{font-family:system-ui,-apple-system,sans-serif;background:#0b1120;color:#f1f5f9;margin:0;padding:20px}}
        .wrap{{max-width:760px;margin:0 auto}}
        form{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;background:#111827;padding:16px;border-radius:14px;border:1px solid #1f2937}}
        input,select,button{{padding:11px 12px;border-radius:10px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:15px}}
        button{{background:#2563eb;border:none;font-weight:700;cursor:pointer}}
        .card{{margin-top:18px;padding:18px;border-radius:16px;border:2px solid}}
        .badge{{display:inline-block;padding:6px 12px;border-radius:999px;font-weight:700;font-size:13px;color:#fff}}
        .karar{{margin-top:10px;font-size:17px;font-weight:700;color:#fde047}}
        .sub{{color:#cbd5e1;font-size:13px}}
        .grid{{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px}}
        .box{{background:rgba(15,23,42,.75);padding:12px;border-radius:12px;font-size:14px;line-height:1.5}}
        .err{{margin-top:16px;padding:14px;border-radius:12px;background:rgba(220,38,38,.2);border:1px solid #ef4444;color:#fecaca}}
      </style>
    </head>
    <body>
      <div class="wrap">
        <h1 style="margin:0 0 14px;font-size:22px">⚽ Maç Analiz v2 — Kural Panosu</h1>
        <form method="get">
          <select name="lig">{opsiyonlar}</select>
          <input name="tarih" value="{tarih}" placeholder="YYYY-MM-DD" />
          <input name="ev" value="{ev}" placeholder="Ev sahibi takım" required />
          <input name="dep" value="{dep}" placeholder="Deplasman takımı" required />
          <button type="submit">Analiz Et</button>
        </form>
        {hata_html}
        {kartlar_html}
      </div>
    </body>
    </html>
    """
