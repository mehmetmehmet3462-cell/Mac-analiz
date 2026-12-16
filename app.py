import os
import time
import math
import re
import html
import unicodedata
from datetime import datetime, timedelta
import requests
from flask import Flask, request, render_template_string

app = Flask(__name__)

API_BASE = "https://api.football-data.org/v4"
API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()

AUTO_LEAGUES = [
    "PL",   # Premier League
    "PD",   # La Liga
    "BL1",  # Bundesliga
    "SA",   # Serie A
    "FL1",  # Ligue 1
    "DED",  # Eredivisie
    "PPL",  # Primeira Liga
    "ELC",  # Championship
    "BSA",  # Brasileirão
    "CL",   # Champions League
]

# Stil ve Eksik Ayarları (Colab parametreleri ile birebir uyumlu)
DEFAULT_SON_N_MAC = 5
DEFAULT_FORM_AGIRLIGI = 0.7
DEFAULT_EV_YUKSEK_HAT = False
DEFAULT_EV_HIZLI_GECIS = True
DEFAULT_DEP_YUKSEK_HAT = True
DEFAULT_DEP_HIZLI_GECIS = False
DEFAULT_EV_SAVUNMA_EKSIK_ETKISI = 0.05
DEFAULT_DEP_SAVUNMA_EKSIK_ETKISI = 0.10

CACHE_TTL_SECONDS = 300
REQUEST_DELAY_SECONDS = 6.5
_CACHE = {}

HTML_PAGE = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Maç Analiz & Karar Panosu</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 16px;
      font-family: 'Segoe UI', Arial, sans-serif;
      background: #0d1321;
      color: #f8fafc;
    }
    .container {
      max-width: 820px;
      margin: 0 auto;
    }
    .card {
      background: #162033;
      border: 1px solid #263552;
      border-radius: 14px;
      padding: 18px;
      margin-bottom: 18px;
    }
    h1 {
      margin: 0 0 14px 0;
      font-size: 20px;
      color: #f8fafc;
    }
    label {
      display: block;
      font-size: 12px;
      color: #94a3b8;
      margin-bottom: 6px;
      text-transform: uppercase;
    }
    input[type="text"], input[type="number"] {
      width: 100%;
      padding: 11px 12px;
      border-radius: 8px;
      border: 1px solid #334155;
      background: #0f172a;
      color: #f8fafc;
      font-size: 15px;
      margin-bottom: 12px;
    }
    .row {
      display: flex;
      gap: 10px;
    }
    .col {
      flex: 1;
    }
    .checks {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 8px;
      margin-bottom: 12px;
      background: #0f172a;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid #263552;
    }
    .chk-item {
      display: flex;
      align-items: center;
      gap: 6px;
      font-size: 12.5px;
      color: #cbd5e1;
      text-transform: none;
      margin: 0;
    }
    button {
      width: 100%;
      padding: 13px;
      border: none;
      border-radius: 8px;
      background: #16a34a;
      color: #ffffff;
      font-size: 16px;
      font-weight: bold;
      cursor: pointer;
    }
    button:hover {
      background: #15803d;
    }
    .error-box {
      background: #450a0a;
      border: 1px solid #dc2626;
      color: #fecaca;
      padding: 12px 14px;
      border-radius: 10px;
      margin-bottom: 16px;
      font-size: 14px;
      word-break: break-word;
    }
    .pano-wrap {
      padding: 20px;
      background: #0f172a;
      color: #f8fafc;
      border: 1px solid #334155;
      border-radius: 14px;
      line-height: 1.65;
      margin-bottom: 18px;
    }
    .kume {
      padding: 16px 18px;
      background: #1e293b;
      border-radius: 10px;
      border: 1px solid #334155;
      margin-bottom: 18px;
    }
    .kume-3adim {
      border-color: #475569;
    }
    .kume-baslik-satiri {
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 12px;
      border-bottom: 1px solid #334155;
      padding-bottom: 10px;
    }
    .takim-baslik {
      font-size: 16px;
      font-weight: 700;
      color: #f8fafc;
    }
    .lig-etiket {
      font-size: 12px;
      color: #94a3b8;
      background: #0f172a;
      padding: 4px 10px;
      border-radius: 6px;
    }
    .puan-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 12px;
    }
    .puan-kutu {
      padding: 10px 12px;
      background: #0f172a;
      border-radius: 8px;
    }
    .puan-kutu.ev { border-left: 3px solid #60a5fa; }
    .puan-kutu.ber { border-left: 3px solid #fbbf24; }
    .puan-kutu.dep { border-left: 3px solid #34d399; }
    .puan-lbl { font-size: 11px; color: #94a3b8; }
    .puan-val { font-size: 17px; font-weight: 700; }
    .puan-val.ev { color: #60a5fa; }
    .puan-val.ber { color: #fbbf24; }
    .puan-val.dep { color: #34d399; }
    .iy-kutu {
      font-size: 13px;
      color: #f8fafc;
      margin-bottom: 12px;
      padding: 10px 12px;
      background: #0f172a;
      border-radius: 8px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }
    .sinyal-rozet {
      font-size: 12px;
      font-weight: 700;
      background: rgba(30, 41, 59, 0.9);
      padding: 4px 10px;
      border-radius: 6px;
    }
    .adim-kutu {
      padding: 12px 14px;
      border-radius: 8px;
      margin-bottom: 12px;
    }
    .adim-kutu:last-child { margin-bottom: 0; }
    .adim-ust { font-size: 11px; font-weight: 700; letter-spacing: 0.5px; }
    .adim-baslik { font-size: 15px; font-weight: 700; color: #f8fafc; margin: 3px 0; }
    .adim-detay { font-size: 12px; color: #cbd5e1; }
    .satir-kriter {
      padding: 8px 12px;
      margin-bottom: 7px;
      border-radius: 6px;
      font-size: 13px;
      line-height: 1.5;
      letter-spacing: 0.2px;
    }
    .ek-puan-kutusu {
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid #334155;
      font-size: 13px;
      color: #cbd5e1;
      line-height: 1.8;
    }
    .saha-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 16px;
    }
    .saha-kutu {
      padding: 14px 16px;
      background: #1e293b;
      border-radius: 10px;
    }
    .saha-kutu.ev { border-top: 3px solid #60a5fa; }
    .saha-kutu.dep { border-top: 3px solid #34d399; }
    .mac-satir { font-size: 13px; color: #e2e8f0; padding: 4px 0; }
    .mac-bos { color: #64748b; font-size: 12px; padding: 4px 0; }
    @media (max-width: 520px) {
      .row { flex-direction: column; gap: 0; }
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="card">
      <h1>Maç Analiz, M1–M9 ve 3 Adımlı Karar Panosu</h1>
      <form method="POST">
        <label for="takim_ikilisi">TAKIM_IKILISI (/ veya - ile)</label>
        <input id="takim_ikilisi" name="takim_ikilisi" type="text"
               value="{{ takim_ikilisi }}" placeholder="Osasuna - malaga" required />

        <div class="row">
          <div class="col">
            <label for="lig_kodu">LIG_KODU (AUTO veya kod)</label>
            <input id="lig_kodu" name="lig_kodu" type="text"
                   value="{{ lig_kodu }}" placeholder="AUTO" />
          </div>
          <div class="col">
            <label for="tarih">TARIH (GG.AA.YYYY veya YYYY-AA-GG)</label>
            <input id="tarih" name="tarih" type="text"
                   value="{{ tarih }}" placeholder="22.11.2026" />
          </div>
          <div class="col">
            <label for="son_n_mac">SON_N_MAC</label>
            <input id="son_n_mac" name="son_n_mac" type="number" min="1" max="15"
                   value="{{ son_n_mac }}" />
          </div>
        </div>

        <div class="checks">
          <label class="chk-item">
            <input type="checkbox" name="ev_yuksek_hat" {% if ev_yuksek_hat %}checked{% endif %} />
            EV_YUKSEK_HAT
          </label>
          <label class="chk-item">
            <input type="checkbox" name="ev_hizli_gecis" {% if ev_hizli_gecis %}checked{% endif %} />
            EV_HIZLI_GECIS
          </label>
          <label class="chk-item">
            <input type="checkbox" name="dep_yuksek_hat" {% if dep_yuksek_hat %}checked{% endif %} />
            DEP_YUKSEK_HAT
          </label>
          <label class="chk-item">
            <input type="checkbox" name="dep_hizli_gecis" {% if dep_hizli_gecis %}checked{% endif %} />
            DEP_HIZLI_GECIS
          </label>
        </div>

        <button type="submit">Analiz Et</button>
      </form>
    </div>

    {% if error %}
      <div class="error-box"><strong>Hata:</strong> {{ error }}</div>
    {% endif %}

    {% if pano_html %}
      {{ pano_html | safe }}
    {% endif %}
  </div>
</body>
</html>
"""


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(
        r"\b(fc|cf|sc|ac|as|cd|ud|rc|sl|ss|fk|sk|bk|afc|cfc|real|atletico|ca|club)\b",
        " ",
        text,
    )
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_date_input(raw_date: str):
    s = (raw_date or "").strip()
    if not s:
        return datetime.utcnow().date()
    if len(s.split(".")) == 2:
        s = f"{s}.{datetime.utcnow().year}"
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Geçersiz tarih: {raw_date}")


def split_teams(raw_pair: str):
    ham = (raw_pair or "").strip()
    temiz = ham.replace(" - ", "/").replace("-", "/")
    parcalar = [p.strip() for p in temiz.split("/") if p.strip()]
    ev = parcalar[0] if len(parcalar) > 0 else ""
    dep = parcalar[1] if len(parcalar) > 1 else ""
    if not ev or not dep:
        raise ValueError("TAKIM_IKILISI 'Ev Sahibi / Deplasman' veya 'Ev Sahibi - Deplasman' şeklinde girilmelidir.")
    return ev, dep


def team_matches(candidate_name: str, query_name: str) -> bool:
    a = (candidate_name or "").lower().strip()
    b = (query_name or "").lower().strip()
    if b and ((b in a) or (a in b)):
        return True
    c_norm = normalize_text(candidate_name)
    q_norm = normalize_text(query_name)
    if not c_norm or not q_norm:
        return False
    if c_norm == q_norm or q_norm in c_norm or c_norm in q_norm:
        return True
    q_tokens = [t for t in q_norm.split() if len(t) >= 3]
    c_tokens = set(c_norm.split())
    return bool(q_tokens) and all(t in c_tokens for t in q_tokens)


def api_get(path: str, params: dict = None):
    if not API_KEY:
        raise RuntimeError("FOOTBALL_DATA_API_KEY tanımlı değil.")

    params = params or {}
    cache_key = (path, tuple(sorted(params.items())))
    now = time.time()

    cached = _CACHE.get(cache_key)
    if cached and (now - cached["ts"]) < CACHE_TTL_SECONDS:
        return cached["data"]

    headers = {"X-Auth-Token": API_KEY}
    url = f"{API_BASE}{path}"

    for attempt in range(2):
        time.sleep(REQUEST_DELAY_SECONDS)
        resp = requests.get(url, headers=headers, params=params, timeout=20)
        if resp.status_code == 429:
            if attempt == 0:
                time.sleep(8)
                continue
            raise RuntimeError(f"API HTTP 429 ({path}): Too Many Requests")
        if resp.status_code >= 400:
            raise RuntimeError(f"API HTTP {resp.status_code} ({path}): {resp.text[:250]}")

        data = resp.json()
        _CACHE[cache_key] = {"ts": time.time(), "data": data}
        return data

    raise RuntimeError(f"API isteği tamamlanamadı ({path})")


def _mac_tarihi_once_veya_esit_mi(match, referans_tarih):
    if not referans_tarih:
        return True
    utc_date = match.get("utcDate", "")
    if not utc_date:
        return True
    try:
        return datetime.fromisoformat(utc_date.replace("Z", "+00:00")).date() <= referans_tarih
    except ValueError:
        return True


def _takim_mac_sonucu(match, team_id):
    if match.get("status") != "FINISHED":
        return None
    ft = match.get("score", {}).get("fullTime", {})
    hg, ag = ft.get("home"), ft.get("away")
    if None in (hg, ag):
        return None

    h_id = match.get("homeTeam", {}).get("id")
    a_id = match.get("awayTeam", {}).get("id")
    if team_id == h_id:
        gf, ga, opp_id = hg, ag, a_id
    elif team_id == a_id:
        gf, ga, opp_id = ag, hg, h_id
    else:
        return None

    sonuc = "W" if gf > ga else ("D" if gf == ga else "L")
    return {"sonuc": sonuc, "gf": gf, "ga": ga, "opp_id": opp_id}


def _tarihe_gore_tablo_olustur(comp_matches, fallback_table, referans_tarih=None):
    takimlar = {}

    for row in fallback_table or []:
        t_info = row.get("team", {})
        tid = t_info.get("id")
        if tid is not None:
            takimlar[tid] = {
                "team": t_info,
                "playedGames": 0,
                "won": 0,
                "draw": 0,
                "lost": 0,
                "goalsFor": 0,
                "goalsAgainst": 0,
                "goalDifference": 0,
                "points": 0,
            }

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        ft = m.get("score", {}).get("fullTime", {})
        hg, ag = ft.get("home"), ft.get("away")
        if None in (hg, ag):
            continue

        h_info, a_info = m.get("homeTeam", {}), m.get("awayTeam", {})
        h_id, a_id = h_info.get("id"), a_info.get("id")
        if None in (h_id, a_id):
            continue

        for tid, t_info in ((h_id, h_info), (a_id, a_info)):
            if tid not in takimlar:
                takimlar[tid] = {
                    "team": t_info,
                    "playedGames": 0,
                    "won": 0,
                    "draw": 0,
                    "lost": 0,
                    "goalsFor": 0,
                    "goalsAgainst": 0,
                    "goalDifference": 0,
                    "points": 0,
                }

        h_rec, a_rec = takimlar[h_id], takimlar[a_id]
        h_rec["playedGames"] += 1
        a_rec["playedGames"] += 1
        h_rec["goalsFor"] += hg
        h_rec["goalsAgainst"] += ag
        a_rec["goalsFor"] += ag
        a_rec["goalsAgainst"] += hg

        if hg > ag:
            h_rec["won"] += 1
            h_rec["points"] += 3
            a_rec["lost"] += 1
        elif ag > hg:
            a_rec["won"] += 1
            a_rec["points"] += 3
            h_rec["lost"] += 1
        else:
            h_rec["draw"] += 1
            a_rec["draw"] += 1
            h_rec["points"] += 1
            a_rec["points"] += 1

    if not takimlar:
        return fallback_table or []

    for rec in takimlar.values():
        rec["goalDifference"] = rec["goalsFor"] - rec["goalsAgainst"]

    sirali = sorted(
        takimlar.values(),
        key=lambda r: (
            r["points"],
            r["goalDifference"],
            r["goalsFor"],
            (r.get("team", {}).get("name") or ""),
        ),
        reverse=True,
    )
    for idx, rec in enumerate(sirali, start=1):
        rec["position"] = idx
    return sirali


def _son_n_mac_form(comp_matches, team_id, n_mac=5, referans_tarih=None):
    kayitlar = []
    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        utc_date = m.get("utcDate", "")
        res = _takim_mac_sonucu(m, team_id)
        if res:
            kayitlar.append((utc_date, res))
    kayitlar.sort(key=lambda x: x[0])
    son_n = [r for _, r in kayitlar[-max(1, n_mac):]]
    if not son_n:
        return None
    return {
        "say": len(son_n),
        "gf_avg": sum(x["gf"] for x in son_n) / len(son_n),
        "ga_avg": sum(x["ga"] for x in son_n) / len(son_n),
        "form_str": "".join(x["sonuc"] for x in son_n),
    }


def _poisson_pmf(k, lam):
    return (math.exp(-lam) * (lam ** k)) / math.factorial(k)


def _olasilik_ve_xg_hesapla(h_row, a_row, h_son_n, a_son_n, form_w, stil_cfg):
    h_played = max(1, h_row.get("playedGames", 1))
    a_played = max(1, a_row.get("playedGames", 1))

    s_h_gf = (h_row.get("goalsFor", h_row.get("gf", 0)) or 0) / h_played
    s_h_ga = (h_row.get("goalsAgainst", h_row.get("ga", 0)) or 0) / h_played
    s_a_gf = (a_row.get("goalsFor", a_row.get("gf", 0)) or 0) / a_played
    s_a_ga = (a_row.get("goalsAgainst", a_row.get("ga", 0)) or 0) / a_played

    n_h_gf = h_son_n["gf_avg"] if h_son_n else s_h_gf
    n_h_ga = h_son_n["ga_avg"] if h_son_n else s_h_ga
    n_a_gf = a_son_n["gf_avg"] if a_son_n else s_a_gf
    n_a_ga = a_son_n["ga_avg"] if a_son_n else s_a_ga

    eff_h_gf = s_h_gf * (1.0 - form_w) + n_h_gf * form_w
    eff_h_ga = s_h_ga * (1.0 - form_w) + n_h_ga * form_w
    eff_a_gf = s_a_gf * (1.0 - form_w) + n_a_gf * form_w
    eff_a_ga = s_a_ga * (1.0 - form_w) + n_a_ga * form_w

    lig_ort = max(0.8, ((s_h_gf + s_a_gf) / 2.0) or 1.35)
    lam_h = ((eff_h_gf * eff_a_ga) / lig_ort) * (1.0 + stil_cfg["dep_savunma_eksik"])
    lam_a = ((eff_a_gf * eff_h_ga) / lig_ort) * (1.0 + stil_cfg["ev_savunma_eksik"])

    stil_kayma = 0.0
    if stil_cfg["ev_yuksek_hat"] and stil_cfg["dep_hizli_gecis"]:
        stil_kayma -= 0.12
    if stil_cfg["dep_yuksek_hat"] and stil_cfg["ev_hizli_gecis"]:
        stil_kayma += 0.12

    lam_h = max(0.15, lam_h * (1.0 + stil_kayma))
    lam_a = max(0.15, lam_a * (1.0 - stil_kayma))

    p_h = p_d = p_a = 0.0
    for g1 in range(7):
        for g2 in range(7):
            pr = _poisson_pmf(g1, lam_h) * _poisson_pmf(g2, lam_a)
            if g1 > g2:
                p_h += pr
            elif g1 == g2:
                p_d += pr
            else:
                p_a += pr

    top = max(1e-9, p_h + p_d + p_a)
    return {
        "p_ev": round((p_h / top) * 100, 1),
        "p_ber": round((p_d / top) * 100, 1),
        "p_dep": round((p_a / top) * 100, 1),
        "xg_ev": round(lam_h, 2),
        "xg_dep": round(lam_a, 2),
        "n_h_gf": n_h_gf,
        "n_h_ga": n_h_ga,
        "n_a_gf": n_a_gf,
        "n_a_ga": n_a_ga,
    }


def _son_iki_saha_maci(comp_matches, team_id, saha="ev", referans_tarih=None):
    filtreli = []
    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        utc_date = m.get("utcDate", "")

        ft = m.get("score", {}).get("fullTime", {})
        hg, ag = ft.get("home"), ft.get("away")
        if None in (hg, ag):
            continue

        h_info, a_info = m.get("homeTeam", {}), m.get("awayTeam", {})
        h_id, a_id = h_info.get("id"), a_info.get("id")
        h_name = h_info.get("shortName") or h_info.get("name", "Ev")
        a_name = a_info.get("shortName") or a_info.get("name", "Dep")

        if saha == "ev" and h_id == team_id:
            filtreli.append((utc_date, f"{h_name} {hg}-{ag} {a_name}"))
        elif saha == "dep" and a_id == team_id:
            filtreli.append((utc_date, f"{h_name} {hg}-{ag} {a_name}"))

    filtreli.sort(key=lambda x: x[0])
    return [metin for _, metin in filtreli[-2:]]


def _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, team_id, opp_team_id, referans_tarih=None):
    m8_1fark = m9_2plus_fark = iy_berabere_say = 0
    t_ortaklar, o_ortaklar = set(), set()

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        r_t = _takim_mac_sonucu(m, team_id)
        if r_t:
            t_ortaklar.add(r_t["opp_id"])
        r_o = _takim_mac_sonucu(m, opp_team_id)
        if r_o:
            o_ortaklar.add(r_o["opp_id"])

    ortak_idler = t_ortaklar & o_ortaklar

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue

        sc = m.get("score", {})
        ht, ft = sc.get("halfTime", {}), sc.get("fullTime", {})
        h_ht, a_ht = ht.get("home"), ht.get("away")
        h_ft, a_ft = ft.get("home"), ft.get("away")
        if None in (h_ht, a_ht, h_ft, a_ft):
            continue

        h_id, a_id = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
        if team_id == h_id and a_id in ortak_idler:
            t_ht, o_ht, t_ft, o_ft = h_ht, a_ht, h_ft, a_ft
        elif team_id == a_id and h_id in ortak_idler:
            t_ht, o_ht, t_ft, o_ft = a_ht, h_ht, a_ft, h_ft
        else:
            continue

        if t_ht == o_ht:
            iy_berabere_say += 1
            if t_ft > o_ft:
                fark = t_ft - o_ft
                if fark == 1:
                    m8_1fark += 1
                elif fark >= 2:
                    m9_2plus_fark += 1

    return m8_1fark, m9_2plus_fark, iy_berabere_say


def _sezon_iy_2y_istatistik(comp_matches, team_id, referans_tarih=None):
    toplam = iy_0 = iy_onde = iy_geride = 0
    iy_gf_toplam = iy_ga_toplam = 0

    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue

        sc = m.get("score", {})
        ht, ft = sc.get("halfTime", {}), sc.get("fullTime", {})
        h_ht, a_ht = ht.get("home"), ht.get("away")
        h_ft, a_ft = ft.get("home"), ft.get("away")
        if None in (h_ht, a_ht, h_ft, a_ft):
            continue

        h_id, a_id = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
        if team_id == h_id:
            t_ht, o_ht, t_ft, o_ft = h_ht, a_ht, h_ft, a_ft
        elif team_id == a_id:
            t_ht, o_ht, t_ft, o_ft = a_ht, h_ht, a_ft, h_ft
        else:
            continue

        toplam += 1
        iy_gf_toplam += t_ht
        iy_ga_toplam += o_ht

        if t_ht == o_ht:
            iy_0 += 1
        elif t_ht > o_ht:
            iy_onde += 1
        else:
            iy_geride += 1

    iy_onde_oran = (iy_onde / toplam * 100.0) if toplam > 0 else 0.0
    iy_gf_avg = (iy_gf_toplam / toplam) if toplam > 0 else 0.0
    iy_ga_avg = (iy_ga_toplam / toplam) if toplam > 0 else 0.0

    return {
        "toplam": toplam,
        "iy_0": iy_0,
        "iy_onde": iy_onde,
        "iy_geride": iy_geride,
        "iy_onde_oran": round(iy_onde_oran, 1),
        "iy_gf_avg": round(iy_gf_avg, 2),
        "iy_ga_avg": round(iy_ga_avg, 2),
    }


def _ortak_rakip_ilk4_analizi(comp_matches, team_id, opp_team_id, referans_tarih=None):
    t_all, o_all = {}, {}
    for m in comp_matches:
        if m.get("status") != "FINISHED":
            continue
        if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        r_t = _takim_mac_sonucu(m, team_id)
        if r_t:
            t_all.setdefault(r_t["opp_id"], []).append(r_t)
        r_o = _takim_mac_sonucu(m, opp_team_id)
        if r_o:
            o_all.setdefault(r_o["opp_id"], []).append(r_o)

    ortak_idler = set(t_all.keys()) & set(o_all.keys())

    def ozet(kayit):
        mac_say = w = d = l = gf = ga = puan = 0
        for oid in ortak_idler:
            for item in kayit.get(oid, []):
                mac_say += 1
                gf += item["gf"]
                ga += item["ga"]
                if item["sonuc"] == "W":
                    w += 1
                    puan += 3
                elif item["sonuc"] == "D":
                    d += 1
                    puan += 2
                else:
                    l += 1
        return {
            "mac_say": mac_say,
            "w": w,
            "d": d,
            "l": l,
            "gf": gf,
            "ga": ga,
            "ort_gf": (gf / mac_say) if mac_say > 0 else 0.0,
            "ort_ga": (ga / mac_say) if mac_say > 0 else 0.0,
            "puan": puan,
        }

    return len(ortak_idler), ozet(t_all), ozet(o_all)


def _uc_adimli_karar_motoru(
    a_label, b_label,
    h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg,
    h_m5, a_m5, h_m8, h_m9, a_m8, a_m9,
    h_iy_stat, a_iy_stat
):
    m3_ga_fark = abs(h_ga_avg - a_ga_avg)
    m3_gf_fark = abs(h_gf_avg - a_gf_avg)
    beraberlik_adayi_020 = m3_ga_fark <= 0.20

    if beraberlik_adayi_020:
        adim1_baslik = "BERABERLİK ADAYI (0.20 Fark Kuralı Aktif)"
        adim1_detay = f"Yenilen Gol Ort: {a_label} {h_ga_avg:.2f} vs {b_label} {a_ga_avg:.2f} | Fark: {m3_ga_fark:.2f} (<= 0.20)"
        adim1_renk = "#f59e0b"
        adim1_bg = "rgba(245, 158, 11, 0.14)"
    else:
        adim1_baslik = "TARAF MAÇI / YENEN-YENİLEN ADAYI (0.20 Fark Aşıldı)"
        adim1_detay = f"Yenilen Gol Ort: {a_label} {h_ga_avg:.2f} vs {b_label} {a_ga_avg:.2f} | Fark: {m3_ga_fark:.2f} (> 0.20)"
        adim1_renk = "#38bdf8"
        adim1_bg = "rgba(56, 189, 248, 0.14)"

    m5_ustun = "A" if h_m5 > a_m5 else ("B" if a_m5 > h_m5 else "ESIT")
    m3_skor_a = (1 if h_gf_avg > a_gf_avg else 0) + (1 if h_ga_avg < a_ga_avg else 0)
    m3_skor_b = (1 if a_gf_avg > h_gf_avg else 0) + (1 if a_ga_avg < h_ga_avg else 0)
    m3_ustun = "A" if m3_skor_a > m3_skor_b else ("B" if m3_skor_b > m3_skor_a else "ESIT")

    if m5_ustun == "A" and m3_ustun == "A":
        adim2_baslik = f"AĞIR BASAN: {a_label} (Tam Uyum: M5 + M3)"
        adim2_renk = "#34d399"
    elif m5_ustun == "B" and m3_ustun == "B":
        adim2_baslik = f"AĞIR BASAN: {b_label} (Tam Uyum: M5 + M3)"
        adim2_renk = "#34d399"
    elif m5_ustun in ("A", "B"):
        secilen_etiket = a_label if m5_ustun == "A" else b_label
        adim2_baslik = f"ÖNE ÇIKAN: {secilen_etiket} (M5 Önde | M3 Direnç/0.20 Kontrol)"
        adim2_renk = "#fbbf24"
    elif m3_ustun in ("A", "B"):
        secilen_etiket = a_label if m3_ustun == "A" else b_label
        adim2_baslik = f"ÖNE ÇIKAN: {secilen_etiket} (M5 Eşit | M3 Üstün)"
        adim2_renk = "#fbbf24"
    else:
        adim2_baslik = "TAM DENGE (M5 ve M3 Eşit)"
        adim2_renk = "#94a3b8"

    adim2_detay = (
        f"M5 Ortak Rakip: {a_label} (+{h_m5}) vs {b_label} (+{a_m5}) | "
        f"M3 Atılan: {h_gf_avg:.2f} vs {a_gf_avg:.2f} (Fark: {m3_gf_fark:.2f})"
    )

    h_iy_oran = h_iy_stat["iy_onde_oran"]
    a_iy_oran = a_iy_stat["iy_onde_oran"]
    h_iy1_35 = h_iy_oran >= 35.0
    a_iy1_35 = a_iy_oran >= 35.0

    h_iy_gf_avg = h_iy_stat["iy_gf_avg"]
    a_iy_gf_avg = a_iy_stat["iy_gf_avg"]
    iy_gol_ort_fark = abs(h_iy_gf_avg - a_iy_gf_avg)

    destek_a = (1 if h_m5 > a_m5 else 0) + m3_skor_a + (1 if (h_m8 + h_m9) > (a_m8 + a_m9) else 0)
    destek_b = (1 if a_m5 > h_m5 else 0) + m3_skor_b + (1 if (a_m8 + a_m9) > (h_m8 + h_m9) else 0)
    ikinci_yari_hak_eden = a_label if destek_a >= destek_b else b_label
    guclu_uyum = abs(destek_a - destek_b) >= 2

    if h_iy1_35 and a_iy1_35:
        if beraberlik_adayi_020:
            kisa_tahmin = f"(Tahmini) İlk Yarı: Gol Dengesiz (Fark: {iy_gol_ort_fark:.2f}) | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#f59e0b"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: Gol Dengesiz (Fark: {iy_gol_ort_fark:.2f}) | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#fbbf24"
    elif h_iy1_35:
        if beraberlik_adayi_020:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {a_label} | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "ÇOK GÜÇLÜ" if (m5_ustun == "A" or m3_ustun == "A") else "GÜÇLÜ"
            adim3_renk = "#34d399" if sinyal_seviyesi == "ÇOK GÜÇLÜ" else "#38bdf8"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {a_label} | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if (m5_ustun == "A" or m3_ustun == "A") else "ZAYIF"
            adim3_renk = "#34d399" if sinyal_seviyesi == "GÜÇLÜ" else "#fbbf24"
    elif a_iy1_35:
        if beraberlik_adayi_020:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {b_label} | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "ÇOK GÜÇLÜ" if (m5_ustun == "B" or m3_ustun == "B") else "GÜÇLÜ"
            adim3_renk = "#34d399" if sinyal_seviyesi == "ÇOK GÜÇLÜ" else "#38bdf8"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: {b_label} | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if (m5_ustun == "B" or m3_ustun == "B") else "ZAYIF"
            adim3_renk = "#34d399" if sinyal_seviyesi == "GÜÇLÜ" else "#fbbf24"
    else:
        if beraberlik_adayi_020:
            kisa_tahmin = "(Tahmini) İlk Yarı: 0 | İkinci Yarı: 0 (0.20 Kural)"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#f59e0b"
        else:
            kisa_tahmin = f"(Tahmini) İlk Yarı: 0 | İkinci Yarı / MS: {ikinci_yari_hak_eden}"
            sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
            adim3_renk = "#34d399" if sinyal_seviyesi == "GÜÇLÜ" else "#fbbf24"

    sinyal_etiketi = f"SİNYAL: {sinyal_seviyesi}"
    adim3_detay = (
        f"İY Galibiyet (>=%35): {a_label} %{h_iy_oran} ({h_iy_stat['iy_onde']}/{h_iy_stat['toplam']}) | "
        f"{b_label} %{a_iy_oran} ({a_iy_stat['iy_onde']}/{a_iy_stat['toplam']}) • "
        f"İY Gol Ort: {a_label} {h_iy_gf_avg:.2f} vs {b_label} {a_iy_gf_avg:.2f} (Fark: {iy_gol_ort_fark:.2f}) • "
        f"0.20 Fark: {m3_ga_fark:.2f} ({'Aktif' if beraberlik_adayi_020 else 'Pasif'})"
    )

    return {
        "adim1_baslik": adim1_baslik,
        "adim1_detay": adim1_detay,
        "adim1_renk": adim1_renk,
        "adim1_bg": adim1_bg,
        "adim2_baslik": adim2_baslik,
        "adim2_detay": adim2_detay,
        "adim2_renk": adim2_renk,
        "adim3_baslik": f"{kisa_tahmin}  [{sinyal_etiketi}]",
        "adim3_detay": adim3_detay,
        "adim3_renk": adim3_renk,
        "kisa_tahmin": kisa_tahmin,
        "sinyal_etiketi": sinyal_etiketi,
    }


def _satir_renklendir_html(satir):
    esc = html.escape(satir)
    renk = "#e2e8f0"
    bg = "rgba(30, 41, 59, 0.55)"
    sol_serit = "#475569"

    if satir.startswith("M1:"):
        renk, sol_serit = "#93c5fd", "#3b82f6"
    elif satir.startswith("M2:"):
        renk, sol_serit = "#c4b5fd", "#8b5cf6"
    elif satir.startswith("M3:"):
        renk, sol_serit, bg = "#fde68a", "#f59e0b", "rgba(245, 158, 11, 0.10)"
    elif satir.startswith("M4"):
        renk, sol_serit = "#67e8f9", "#06b6d4"
    elif satir.startswith("M5"):
        renk, sol_serit, bg = "#6ee7b7", "#10b981", "rgba(16, 185, 129, 0.10)"
    elif satir.startswith("M6:"):
        renk, sol_serit = "#f9a8d4", "#ec4899"
    elif satir.startswith("M7:"):
        renk, sol_serit = "#fdba74", "#f97316"
    elif satir.startswith("M8") or satir.startswith("M9"):
        renk, sol_serit, bg = "#fca5a5", "#ef4444", "rgba(239, 68, 68, 0.09)"

    return (
        f'<div class="satir-kriter" style="background: {bg}; border-left: 3px solid {sol_serit}; color: {renk};">{esc}</div>'
    )


def _liste_html(items):
    if not items:
        return '<div class="mac-bos">Kayıtlı maç yok</div>'
    return "".join(f'<div class="mac-satir">• {html.escape(x)}</div>' for x in items)


def build_full_pano_html(ev_girisi, dep_girisi, hedef_tarih, hafta_girisi, tespit_lig, mac, comp_matches, table, son_n_mac, stil_cfg):
    hafta_no = hafta_girisi if hafta_girisi > 0 else mac.get("matchday", 0)
    home_info, away_info = mac.get("homeTeam", {}), mac.get("awayTeam", {})
    home_id, away_id = home_info.get("id"), away_info.get("id")
    home_name, away_name = home_info.get("name", ev_girisi), away_info.get("name", dep_girisi)

    a_label, b_label = f"A: {home_name}", f"B: {away_name}"

    pos_map = {r.get("team", {}).get("id"): r.get("position") for r in table}
    row_map = {r.get("team", {}).get("id"): r for r in table}

    h_row, a_row = row_map.get(home_id, {}), row_map.get(away_id, {})
    h_pos, a_pos = pos_map.get(home_id, 99), pos_map.get(away_id, 99)

    h_played, a_played = max(1, h_row.get("playedGames", 1)), max(1, a_row.get("playedGames", 1))
    h_won, a_won = h_row.get("won", 0), a_row.get("won", 0)
    h_draw, a_draw = h_row.get("draw", 0), a_row.get("draw", 0)
    h_gf, a_gf = h_row.get("goalsFor", h_row.get("gf", 0)), a_row.get("goalsFor", a_row.get("gf", 0))
    h_ga, a_ga = h_row.get("goalsAgainst", h_row.get("ga", 0)), a_row.get("goalsAgainst", a_row.get("ga", 0))

    h_gf_avg, a_gf_avg = h_gf / h_played, a_gf / a_played
    h_ga_avg, a_ga_avg = h_ga / h_played, a_ga / a_played

    puan_ev = puan_ber = puan_dep = 100.0
    detaylar = []

    puan_ev += 1.0
    detaylar.append(f"M1: Saha avantaji -> {a_label} (+1)")
    if abs(h_pos - a_pos) > 5:
        if h_pos < a_pos:
            puan_ev += 1.0
            detaylar.append(f"M1: Sira farki > 5 ({h_pos} vs {a_pos}) -> {a_label} (+1)")
        else:
            puan_dep += 1.0
            detaylar.append(f"M1: Sira farki > 5 ({a_pos} vs {h_pos}) -> {b_label} (+1)")

    if h_draw > a_draw:
        puan_ev += 1.0
        detaylar.append(f"M2: Beraberlik fazla ({h_draw} vs {a_draw}) -> {a_label} (+1)")
    elif a_draw > h_draw:
        puan_dep += 1.0
        detaylar.append(f"M2: Beraberlik fazla ({a_draw} vs {h_draw}) -> {b_label} (+1)")

    if h_gf_avg > a_gf_avg:
        puan_ev += 1.0
        detaylar.append(f"M3: Mac basi atilan gol ({h_gf_avg:.2f} vs {a_gf_avg:.2f}) -> {a_label} (+1)")
    elif a_gf_avg > h_gf_avg:
        puan_dep += 1.0
        detaylar.append(f"M3: Mac basi atilan gol ({a_gf_avg:.2f} vs {h_gf_avg:.2f}) -> {b_label} (+1)")

    if h_ga_avg < a_ga_avg:
        puan_ev += 1.0
        detaylar.append(f"M3: Mac basi yenilen gol ({h_ga_avg:.2f} vs {a_ga_avg:.2f}) -> {a_label} (+1)")
    elif a_ga_avg < h_ga_avg:
        puan_dep += 1.0
        detaylar.append(f"M3: Mac basi yenilen gol ({a_ga_avg:.2f} vs {h_ga_avg:.2f}) -> {b_label} (+1)")

    if abs(h_played - a_played) <= 1 and abs(h_ga - a_ga) >= 4:
        if h_ga < a_ga:
            detaylar.append(f"M4: {a_label} Defans iyi ({h_ga} vs {a_ga}) | {b_label} Defans kotu")
        else:
            detaylar.append(f"M4: {b_label} Defans iyi ({a_ga} vs {h_ga}) | {a_label} Defans kotu")

    def ortak_rakip_puani(tid, oid_rakip, referans_tarih=None):
        t_map, o_map = {}, {}
        for m in comp_matches:
            if m.get("status") != "FINISHED":
                continue
            if not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
                continue
            r_t = _takim_mac_sonucu(m, tid)
            if r_t:
                t_map.setdefault(r_t["opp_id"], []).append(r_t["sonuc"])
            r_o = _takim_mac_sonucu(m, oid_rakip)
            if r_o:
                o_map.setdefault(r_o["opp_id"], []).append(r_o["sonuc"])
        ortak_idler = set(t_map.keys()) & set(o_map.keys())
        top_puan = 0
        for oid in ortak_idler:
            for s in t_map[oid]:
                if s == "W":
                    top_puan += 3
                elif s == "D":
                    top_puan += 2
        return top_puan, len(ortak_idler)

    h_m5, h_ortak_say = ortak_rakip_puani(home_id, away_id, hedef_tarih)
    a_m5, a_ortak_say = ortak_rakip_puani(away_id, home_id, hedef_tarih)
    puan_ev += h_m5
    puan_dep += a_m5
    detaylar.append(f"M5 ({a_label}): {h_ortak_say} ortak rakip -> (+{h_m5})")
    detaylar.append(f"M5 ({b_label}): {a_ortak_say} ortak rakip -> (+{a_m5})")

    if abs(h_won - a_won) > 2 and abs(h_draw - a_draw) > 2:
        if h_won > a_won and h_draw > a_draw:
            puan_ev += 2.0
            detaylar.append(f"M6: G ve B farki > 2 -> {a_label} (+2)")
        elif a_won > h_won and a_draw > h_draw:
            puan_dep += 2.0
            detaylar.append(f"M6: G ve B farki > 2 -> {b_label} (+2)")

    for tid, t_etiket, tpos, tdraw, tga_avg, is_home in [
        (home_id, a_label, h_pos, h_draw, h_ga_avg, True),
        (away_id, b_label, a_pos, a_draw, a_ga_avg, False),
    ]:
        ust_takimlar = [r for r in table if r.get("position", 99) < tpos]
        uygun_say = sum(
            1 for ur in ust_takimlar
            if tdraw > ur.get("draw", 0) and tga_avg < (ur.get("goalsAgainst", ur.get("ga", 0)) / max(1, ur.get("playedGames", 1)))
        )
        if uygun_say >= 2:
            if is_home:
                puan_ev += 1.0
            else:
                puan_dep += 1.0
            detaylar.append(f"M7: Ustteki {uygun_say} takima gore fazla B ve az yenilen gol -> {t_etiket} (+1)")

    h_m8, h_m9, h_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, home_id, away_id, hedef_tarih)
    a_m8, a_m9, a_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, away_id, home_id, hedef_tarih)
    h_ek_puan, a_ek_puan = h_m8 + h_m9, a_m8 + a_m9
    puan_ev += h_ek_puan
    puan_dep += a_ek_puan

    detaylar.append(f"M8 ({a_label}): {h_iy_b} IY beraberliginden 1 farkla galibiyet -> (+{h_m8})")
    detaylar.append(f"M9 ({a_label}): {h_iy_b} IY beraberliginden 2+ farkla galibiyet -> (+{h_m9})")
    detaylar.append(f"M8 ({b_label}): {a_iy_b} IY beraberliginden 1 farkla galibiyet -> (+{a_m8})")
    detaylar.append(f"M9 ({b_label}): {a_iy_b} IY beraberliginden 2+ farkla galibiyet -> (+{a_m9})")

    h_son_n = _son_n_mac_form(comp_matches, home_id, son_n_mac, hedef_tarih)
    a_son_n = _son_n_mac_form(comp_matches, away_id, son_n_mac, hedef_tarih)
    prob = _olasilik_ve_xg_hesapla(h_row, a_row, h_son_n, a_son_n, DEFAULT_FORM_AGIRLIGI, stil_cfg)

    h_iy_stat = _sezon_iy_2y_istatistik(comp_matches, home_id, hedef_tarih)
    a_iy_stat = _sezon_iy_2y_istatistik(comp_matches, away_id, hedef_tarih)

    karar = _uc_adimli_karar_motoru(
        a_label, b_label,
        h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg,
        h_m5, a_m5, h_m8, h_m9, a_m8, a_m9,
        h_iy_stat, a_iy_stat
    )

    a_son2_ev = _son_iki_saha_maci(comp_matches, home_id, saha="ev", referans_tarih=hedef_tarih)
    a_son2_dep = _son_iki_saha_maci(comp_matches, home_id, saha="dep", referans_tarih=hedef_tarih)
    b_son2_ev = _son_iki_saha_maci(comp_matches, away_id, saha="ev", referans_tarih=hedef_tarih)
    b_son2_dep = _son_iki_saha_maci(comp_matches, away_id, saha="dep", referans_tarih=hedef_tarih)

    detay_satirlari_html = "".join(_satir_renklendir_html(d) for d in detaylar)

    # 2. Bölüm — Ortak Rakip Derin Analizi
    ortak_detaylar = []
    if abs(h_pos - a_pos) > 5:
        if h_pos < a_pos:
            ortak_detaylar.append(f"M1: Sira farki > 5 ({h_pos} vs {a_pos}) -> {a_label} (+1)")
        else:
            ortak_detaylar.append(f"M1: Sira farki > 5 ({a_pos} vs {h_pos}) -> {b_label} (+1)")
    if h_draw > a_draw:
        ortak_detaylar.append(f"M2: Beraberlik fazla ({h_draw} vs {a_draw}) -> {a_label} (+1)")
    elif a_draw > h_draw:
        ortak_detaylar.append(f"M2: Beraberlik fazla ({a_draw} vs {h_draw}) -> {b_label} (+1)")
    if h_gf_avg > a_gf_avg:
        ortak_detaylar.append(f"M3: Mac basi atilan gol ort ({h_gf_avg:.2f} vs {a_gf_avg:.2f}) -> {a_label} (+1)")
    elif a_gf_avg > h_gf_avg:
        ortak_detaylar.append(f"M3: Mac basi atilan gol ort ({a_gf_avg:.2f} vs {h_gf_avg:.2f}) -> {b_label} (+1)")
    if h_ga_avg < a_ga_avg:
        ortak_detaylar.append(f"M3: Mac basi yenilen gol ort azligi ({h_ga_avg:.2f} vs {a_ga_avg:.2f}) -> {a_label} (+1)")
    elif a_ga_avg < h_ga_avg:
        ortak_detaylar.append(f"M3: Mac basi yenilen gol ort azligi ({a_ga_avg:.2f} vs {h_ga_avg:.2f}) -> {b_label} (+1)")
    if abs(h_ga - a_ga) >= 4:
        if h_ga < a_ga:
            ortak_detaylar.append(f"M4 (Defans): {a_label} Defans iyi ({h_ga} vs {a_ga}) | {b_label} Defans kotu")
        else:
            ortak_detaylar.append(f"M4 (Defans): {b_label} Defans iyi ({a_ga} vs {h_ga}) | {a_label} Defans kotu")

    ortak_say, h_ort, a_ort = _ortak_rakip_ilk4_analizi(comp_matches, home_id, away_id, hedef_tarih)
    ortak_puan_ev = ortak_puan_dep = 100.0
    ortak_detaylar.append(
        f"M5 (Ortak Rakip): {ortak_say} rakip | {a_label}: {h_ort['mac_say']} mac ({h_ort['puan']}p) | "
        f"{b_label}: {a_ort['mac_say']} mac ({a_ort['puan']}p)"
    )
    if abs(h_ort["puan"] - a_ort["puan"]) > 5:
        if h_ort["puan"] > a_ort["puan"]:
            ortak_puan_ev += 1.0
            ortak_detaylar.append(f"M5->1: Ortak rakip puan farki > 5 ({h_ort['puan']} vs {a_ort['puan']}) -> {a_label} (+1)")
        else:
            ortak_puan_dep += 1.0
            ortak_detaylar.append(f"M5->1: Ortak rakip puan farki > 5 ({a_ort['puan']} vs {h_ort['puan']}) -> {b_label} (+1)")
    if h_ort["d"] > a_ort["d"]:
        ortak_puan_ev += 1.0
        ortak_detaylar.append(f"M5->2: Ortak rakipte beraberlik fazla ({h_ort['d']} vs {a_ort['d']}) -> {a_label} (+1)")
    elif a_ort["d"] > h_ort["d"]:
        ortak_puan_dep += 1.0
        ortak_detaylar.append(f"M5->2: Ortak rakipte beraberlik fazla ({a_ort['d']} vs {h_ort['d']}) -> {b_label} (+1)")
    if h_ort["mac_say"] > 0 and a_ort["mac_say"] > 0:
        if h_ort["ort_gf"] > a_ort["ort_gf"]:
            ortak_puan_ev += 1.0
            ortak_detaylar.append(f"M5->3: Ortak rakip atilan gol ort ({h_ort['ort_gf']:.2f} vs {a_ort['ort_gf']:.2f}) -> {a_label} (+1)")
        elif a_ort["ort_gf"] > h_ort["ort_gf"]:
            ortak_puan_dep += 1.0
            ortak_detaylar.append(f"M5->3: Ortak rakip atilan gol ort ({a_ort['ort_gf']:.2f} vs {h_ort['ort_gf']:.2f}) -> {b_label} (+1)")
        if h_ort["ort_ga"] < a_ort["ort_ga"]:
            ortak_puan_ev += 1.0
            ortak_detaylar.append(f"M5->3: Ortak rakip yenilen gol ort ({h_ort['ort_ga']:.2f} vs {a_ort['ort_ga']:.2f}) -> {a_label} (+1)")
        elif a_ort["ort_ga"] < h_ort["ort_ga"]:
            ortak_puan_dep += 1.0
            ortak_detaylar.append(f"M5->3: Ortak rakip yenilen gol ort ({a_ort['ort_ga']:.2f} vs {h_ort['ort_ga']:.2f}) -> {b_label} (+1)")
    if abs(h_ort["mac_say"] - a_ort["mac_say"]) <= 1 and abs(h_ort["ga"] - a_ort["ga"]) >= 4:
        if h_ort["ga"] < a_ort["ga"]:
            ortak_detaylar.append(f"M5->4 (Defans): {a_label} Defans iyi ({h_ort['ga']} vs {a_ort['ga']}) | {b_label} Defans kotu")
        else:
            ortak_detaylar.append(f"M5->4 (Defans): {b_label} Defans iyi ({a_ort['ga']} vs {h_ort['ga']}) | {a_label} Defans kotu")

    ortak_satirlar_html = "".join(_satir_renklendir_html(d) for d in ortak_detaylar)

    return f"""
    <div id="sonuc-ust" class="pano-wrap">
      <div class="kume">
        <div class="kume-baslik-satiri">
          <span class="takim-baslik">{html.escape(a_label)} <span style="color:#64748b;">vs</span> {html.escape(b_label)}</span>
          <span class="lig-etiket">Lig: {html.escape(str(tespit_lig))} | Hafta: {hafta_no} | Tarih: {hedef_tarih.strftime('%d.%m.%Y')}</span>
        </div>

        <div class="puan-grid">
          <div class="puan-kutu ev">
            <div class="puan-lbl">EV SAHİBİ PUAN</div>
            <div class="puan-val ev">{puan_ev:.1f}</div>
          </div>
          <div class="puan-kutu ber">
            <div class="puan-lbl">BERABERLİK BAZ</div>
            <div class="puan-val ber">{puan_ber:.1f}</div>
          </div>
          <div class="puan-kutu dep">
            <div class="puan-lbl">DEPLASMAN PUAN</div>
            <div class="puan-val dep">{puan_dep:.1f}</div>
          </div>
        </div>

        <div class="iy-kutu" style="border-left: 4px solid {karar['adim3_renk']};">
          <div>
            <span style="font-size:11px; color:#94a3b8; display:block;">İY / 2Y TAHMİNİ</span>
            <strong>{html.escape(karar['kisa_tahmin'])}</strong>
          </div>
          <span class="sinyal-rozet" style="color:{karar['adim3_renk']};">{html.escape(karar['sinyal_etiketi'])}</span>
        </div>

        <div style="font-size: 13px; color: #cbd5e1; padding-top: 4px;">
          <strong style="color:#38bdf8;">Olasılık (Poisson):</strong> {html.escape(a_label)} <strong>%{prob['p_ev']}</strong> &nbsp;|&nbsp; Beraberlik <strong>%{prob['p_ber']}</strong> &nbsp;|&nbsp; {html.escape(b_label)} <strong>%{prob['p_dep']}</strong>
          &nbsp;&nbsp;•&nbsp;&nbsp; <strong style="color:#f472b6;">Beklenen Gol (xG):</strong> {prob['xg_ev']} - {prob['xg_dep']}
        </div>
        <div style="font-size: 12px; color: #94a3b8; margin-top: 8px;">
          <strong>Son {son_n_mac} Maç Form:</strong> {html.escape(a_label)} [{h_son_n['form_str'] if h_son_n else 'YOK'}] ({prob['n_h_gf']:.2f}A / {prob['n_h_ga']:.2f}Y) &nbsp;|&nbsp;
          {html.escape(b_label)} [{a_son_n['form_str'] if a_son_n else 'YOK'}] ({prob['n_a_gf']:.2f}A / {prob['n_a_ga']:.2f}Y)
        </div>
      </div>

      <div class="kume kume-3adim">
        <div style="font-size: 14px; font-weight: 700; color: #f8fafc; letter-spacing: 0.4px; margin-bottom: 14px; text-transform: uppercase;">
          3 Adımlı Karar Özeti
        </div>

        <div class="adim-kutu" style="background: {karar['adim1_bg']}; border-left: 4px solid {karar['adim1_renk']};">
          <div class="adim-ust" style="color: {karar['adim1_renk']};">1. ADIM — 0.20 FARK KURALI & BERABERLİK FİLTRESİ</div>
          <div class="adim-baslik">{html.escape(karar['adim1_baslik'])}</div>
          <div class="adim-detay">{html.escape(karar['adim1_detay'])}</div>
        </div>

        <div class="adim-kutu" style="background: rgba(15, 23, 42, 0.75); border-left: 4px solid {karar['adim2_renk']};">
          <div class="adim-ust" style="color: {karar['adim2_renk']};">2. ADIM — YENEN / YENİLEN (M5 + M3 TAÇLANDIRMA)</div>
          <div class="adim-baslik">{html.escape(karar['adim2_baslik'])}</div>
          <div class="adim-detay">{html.escape(karar['adim2_detay'])}</div>
        </div>

        <div class="adim-kutu" style="background: rgba(15, 23, 42, 0.75); border-left: 4px solid {karar['adim3_renk']};">
          <div class="adim-ust" style="color: {karar['adim3_renk']};">3. ADIM — %35 İY GALİBİYET / DENGESİZLİK & 0.20 İKİNCİ YARI KURAL</div>
          <div class="adim-baslik">{html.escape(karar['adim3_baslik'])}</div>
          <div class="adim-detay">{html.escape(karar['adim3_detay'])}</div>
        </div>
      </div>

      <div class="kume">
        <div style="font-size: 14px; font-weight: 700; color: #f8fafc; margin-bottom: 12px;">M1 – M9 Kriter Dökümü</div>
        {detay_satirlari_html}
        <div class="ek-puan-kutusu">
          <div>{html.escape(a_label)} İY beraberlik {h_iy_b} (<span style="color:#f87171; font-weight:700;">{h_m8}</span>):(<span style="color:#34d399; font-weight:700;">{h_m9}</span>) = <strong>{h_ek_puan} puan</strong></div>
          <div>{html.escape(b_label)} İY beraberlik {a_iy_b} (<span style="color:#f87171; font-weight:700;">{a_m8}</span>):(<span style="color:#34d399; font-weight:700;">{a_m9}</span>) = <strong>{a_ek_puan} puan</strong></div>
        </div>
      </div>

      <div class="kume">
        <div class="kume-baslik-satiri">
          <span style="font-size: 15px; font-weight: 700; color: #38bdf8;">2. BÖLÜM — ORTAK RAKİP DERİN ANALİZİ</span>
          <span style="font-size: 12px; color: #94a3b8;">Ev: <strong style="color:#60a5fa;">{ortak_puan_ev:.1f}</strong> &nbsp;|&nbsp; Ber: <strong style="color:#fbbf24;">100.0</strong> &nbsp;|&nbsp; Dep: <strong style="color:#34d399;">{ortak_puan_dep:.1f}</strong></span>
        </div>
        {ortak_satirlar_html}
      </div>

      <div class="saha-grid">
        <div class="saha-kutu ev">
          <div style="font-weight:700; color:#60a5fa; margin-bottom: 8px;">{html.escape(a_label)}</div>
          <div style="font-size:12px; color:#94a3b8; margin-top: 4px;">Kendi Sahası Son 2 Maç:</div>
          {_liste_html(a_son2_ev)}
          <div style="font-size:12px; color:#94a3b8; margin-top: 10px;">Deplasman Son 2 Maç:</div>
          {_liste_html(a_son2_dep)}
        </div>

        <div class="saha-kutu dep">
          <div style="font-weight:700; color:#34d399; margin-bottom: 8px;">{html.escape(b_label)}</div>
          <div style="font-size:12px; color:#94a3b8; margin-top: 4px;">Kendi Sahası Son 2 Maç:</div>
          {_liste_html(b_son2_ev)}
          <div style="font-size:12px; color:#94a3b8; margin-top: 10px;">Deplasman Son 2 Maç:</div>
          {_liste_html(b_son2_dep)}
        </div>
      </div>
    </div>
    """


def search_league_for_match(league_code: str, team_a: str, team_b: str, hedef_tarih, son_n_mac: int, stil_cfg: dict):
    d_from = (hedef_tarih - timedelta(days=2)).isoformat()
    d_to = (hedef_tarih + timedelta(days=2)).isoformat()

    matches_data = api_get(f"/competitions/{league_code}/matches", params={"dateFrom": d_from, "dateTo": d_to})
    aday_maclar = matches_data.get("matches", [])

    secilen_mac = None
    for m in aday_maclar:
        h_name = m.get("homeTeam", {}).get("name", "")
        a_name = m.get("awayTeam", {}).get("name", "")
        if team_matches(h_name, team_a) and team_matches(a_name, team_b):
            secilen_mac = m
            break

    if not secilen_mac:
        for m in aday_maclar:
            h_name = m.get("homeTeam", {}).get("name", "")
            a_name = m.get("awayTeam", {}).get("name", "")
            if team_matches(h_name, team_a) or team_matches(a_name, team_b):
                secilen_mac = m
                break

    if not secilen_mac:
        return None

    standings_data = api_get(f"/competitions/{league_code}/standings")
    raw_table = next((st.get("table", []) for st in standings_data.get("standings", []) if st.get("type") == "TOTAL"), [])
    comp_matches = api_get(f"/competitions/{league_code}/matches").get("matches", aday_maclar)
    table = _tarihe_gore_tablo_olustur(comp_matches, raw_table, hedef_tarih)
    tespit_lig = secilen_mac.get("competition", {}).get("code") or league_code

    return build_full_pano_html(
        team_a, team_b, hedef_tarih, 0, tespit_lig,
        secilen_mac, comp_matches, table, son_n_mac, stil_cfg
    )


@app.route("/", methods=["GET", "POST"])
def index():
    takim_ikilisi = "Osasuna - malaga"
    lig_kodu = "AUTO"
    tarih = "22.11.2026"
    son_n_mac = DEFAULT_SON_N_MAC
    ev_yuksek_hat = DEFAULT_EV_YUKSEK_HAT
    ev_hizli_gecis = DEFAULT_EV_HIZLI_GECIS
    dep_yuksek_hat = DEFAULT_DEP_YUKSEK_HAT
    dep_hizli_gecis = DEFAULT_DEP_HIZLI_GECIS
    error = None
    pano_html = None

    if request.method == "POST":
        takim_ikilisi = (request.form.get("takim_ikilisi") or "").strip()
        lig_kodu = (request.form.get("lig_kodu") or "AUTO").strip().strip(",").upper() or "AUTO"
        tarih = (request.form.get("tarih") or "").strip()
        son_n_mac = max(1, min(15, int(request.form.get("son_n_mac") or DEFAULT_SON_N_MAC)))
        ev_yuksek_hat = bool(request.form.get("ev_yuksek_hat"))
        ev_hizli_gecis = bool(request.form.get("ev_hizli_gecis"))
        dep_yuksek_hat = bool(request.form.get("dep_yuksek_hat"))
        dep_hizli_gecis = bool(request.form.get("dep_hizli_gecis"))

        stil_cfg = {
            "ev_yuksek_hat": ev_yuksek_hat,
            "ev_hizli_gecis": ev_hizli_gecis,
            "dep_yuksek_hat": dep_yuksek_hat,
            "dep_hizli_gecis": dep_hizli_gecis,
            "ev_savunma_eksik": DEFAULT_EV_SAVUNMA_EKSIK_ETKISI,
            "dep_savunma_eksik": DEFAULT_DEP_SAVUNMA_EKSIK_ETKISI,
        }

        try:
            team_a, team_b = split_teams(takim_ikilisi)
            hedef_tarih = parse_date_input(tarih)

            if lig_kodu == "AUTO":
                for code in AUTO_LEAGUES:
                    found = search_league_for_match(code, team_a, team_b, hedef_tarih, son_n_mac, stil_cfg)
                    if found:
                        pano_html = found
                        break
                if not pano_html:
                    error = "AUTO modunda taranan liglerde eşleşen maç bulunamadı."
            else:
                pano_html = search_league_for_match(lig_kodu, team_a, team_b, hedef_tarih, son_n_mac, stil_cfg)
                if not pano_html:
                    error = f"{lig_kodu} liginde eşleşen maç bulunamadı."

        except Exception as exc:
            error = f"{type(exc).__name__} -> {exc}"

    return render_template_string(
        HTML_PAGE,
        takim_ikilisi=takim_ikilisi,
        lig_kodu=lig_kodu,
        tarih=tarih,
        son_n_mac=son_n_mac,
        ev_yuksek_hat=ev_yuksek_hat,
        ev_hizli_gecis=ev_hizli_gecis,
        dep_yuksek_hat=dep_yuksek_hat,
        dep_hizli_gecis=dep_hizli_gecis,
        error=error,
        pano_html=pano_html,
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
