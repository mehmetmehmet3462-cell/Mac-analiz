from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import html
import math
import os
import threading
import time
from flask import Flask, render_template_string, request
import requests

app = Flask(__name__)

BASE_URL = "https://api.football-data.org/v4"
API_KEY = os.getenv("FOOTBALL_DATA_API_KEY", "")
CACHE_TTL_SECONDS = 900

_CACHE_LOCK = threading.Lock()
_CACHE = {}
_HTTP_SESSION = requests.Session()


def _headers(api_key):
    key = (api_key or "").strip()
    if not key:
        raise ValueError("FOOTBALL_DATA_API_KEY ortam degiskeni bos olamaz.")
    return {"X-Auth-Token": key}


def _api_get(api_key, endpoint, params=None, ttl=CACHE_TTL_SECONDS):
    key = (endpoint, tuple(sorted((params or {}).items())))
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
    url = f"{BASE_URL}{endpoint}"
    resp = _HTTP_SESSION.get(url, headers=_headers(api_key), params=params, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"API HTTP {resp.status_code} ({endpoint}): {resp.text[:250]}")
    data = resp.json()
    with _CACHE_LOCK:
        _CACHE[key] = (now, data)
    return data


def _takim_ikilisi_ayir(ikili_str):
    ham = (ikili_str or "").strip()
    temiz = ham.replace(" - ", "/").replace("-", "/")
    parcalar = [p.strip() for p in temiz.split("/") if p.strip()]
    ev = parcalar[0] if len(parcalar) > 0 else ""
    dep = parcalar[1] if len(parcalar) > 1 else ""
    if not ev or not dep:
        raise ValueError("TAKIM_IKILISI 'Ev Sahibi / Deplasman' seklinde girilmelidir.")
    return ev, dep


def _tarih_parse(tarih_str):
    s = (tarih_str or "").strip()
    if len(s.split(".")) == 2:
        s = f"{s}.2026"
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Gecersiz tarih: {tarih_str}")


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


def _isim_eslesir_mi(aday_adi, aranan_adi):
    a = (aday_adi or "").lower().strip()
    b = (aranan_adi or "").lower().strip()
    if not b:
        return False
    return (b in a) or (a in b)


def _mac_ve_lig_bul(api_key, lig_kodu, ev_adi, dep_adi, hedef_tarih):
    kod = (lig_kodu or "").strip().upper()
    d_from = (hedef_tarih - timedelta(days=2)).isoformat()
    d_to = (hedef_tarih + timedelta(days=2)).isoformat()

    if kod and kod != "AUTO":
        data = _api_get(api_key, f"/competitions/{kod}/matches", params={"dateFrom": d_from, "dateTo": d_to})
    else:
        data = _api_get(api_key, "/matches", params={"dateFrom": d_from, "dateTo": d_to})

    aday_maclar = data.get("matches", [])

    for m in aday_maclar:
        h_name = m.get("homeTeam", {}).get("name", "")
        a_name = m.get("awayTeam", {}).get("name", "")
        if _isim_eslesir_mi(h_name, ev_adi) and _isim_eslesir_mi(a_name, dep_adi):
            comp = m.get("competition", {})
            return m, comp.get("code") or (kod if kod and kod != "AUTO" else "UNKNOWN"), comp.get("id")

    for m in aday_maclar:
        h_name = m.get("homeTeam", {}).get("name", "")
        a_name = m.get("awayTeam", {}).get("name", "")
        if _isim_eslesir_mi(h_name, ev_adi) or _isim_eslesir_mi(a_name, dep_adi):
            comp = m.get("competition", {})
            return m, comp.get("code") or (kod if kod and kod != "AUTO" else "UNKNOWN"), comp.get("id")

    raise ValueError(f"Mac bulunamadi ({ev_adi} vs {dep_adi}, {d_from}..{d_to}).")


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
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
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
        key=lambda r: (r["points"], r["goalDifference"], r["goalsFor"], r.get("team", {}).get("name") or ""),
        reverse=True,
    )
    for idx, rec in enumerate(sirali, start=1):
        rec["position"] = idx
    return sirali


def _son_n_mac_form(comp_matches, team_id, n_mac=5, referans_tarih=None):
    kayitlar = []
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        res = _takim_mac_sonucu(m, team_id)
        if res:
            kayitlar.append((m.get("utcDate", ""), res))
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


def _olasilik_ve_xg_hesapla(h_row, a_row, h_son_n, a_son_n, form_w, cfg):
    h_played = max(1, h_row.get("playedGames", 1))
    a_played = max(1, a_row.get("playedGames", 1))

    s_h_gf = (h_row.get("goalsFor", 0) or 0) / h_played
    s_h_ga = (h_row.get("goalsAgainst", 0) or 0) / h_played
    s_a_gf = (a_row.get("goalsFor", 0) or 0) / a_played
    s_a_ga = (a_row.get("goalsAgainst", 0) or 0) / a_played

    n_h_gf = h_son_n["gf_avg"] if h_son_n else s_h_gf
    n_h_ga = h_son_n["ga_avg"] if h_son_n else s_h_ga
    n_a_gf = a_son_n["gf_avg"] if a_son_n else s_a_gf
    n_a_ga = a_son_n["ga_avg"] if a_son_n else s_a_ga

    eff_h_gf = s_h_gf * (1.0 - form_w) + n_h_gf * form_w
    eff_h_ga = s_h_ga * (1.0 - form_w) + n_h_ga * form_w
    eff_a_gf = s_a_gf * (1.0 - form_w) + n_a_gf * form_w
    eff_a_ga = s_a_ga * (1.0 - form_w) + n_a_ga * form_w

    lig_ort = max(0.8, ((s_h_gf + s_a_gf) / 2.0) or 1.35)
    lam_h = ((eff_h_gf * eff_a_ga) / lig_ort) * (1.0 + cfg["dep_savunma_eksik"])
    lam_a = ((eff_a_gf * eff_h_ga) / lig_ort) * (1.0 + cfg["ev_savunma_eksik"])

    stil_kayma = 0.0
    if cfg["ev_yuksek_hat"] and cfg["dep_hizli_gecis"]:
        stil_kayma -= 0.12
    if cfg["dep_yuksek_hat"] and cfg["ev_hizli_gecis"]:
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

    top = p_h + p_d + p_a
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
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        ft = m.get("score", {}).get("fullTime", {})
        hg, ag = ft.get("home"), ft.get("away")
        if None in (hg, ag):
            continue
        h_info, a_info = m.get("homeTeam", {}), m.get("awayTeam", {})
        h_name = h_info.get("shortName") or h_info.get("name", "Ev")
        a_name = a_info.get("shortName") or a_info.get("name", "Dep")
        if (saha == "ev" and h_info.get("id") == team_id) or (saha == "dep" and a_info.get("id") == team_id):
            filtreli.append((m.get("utcDate", ""), f"{h_name} {hg}-{ag} {a_name}"))
    filtreli.sort(key=lambda x: x[0])
    return [metin for _, metin in filtreli[-2:]]


def _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, team_id, opp_team_id, referans_tarih=None):
    m8_1fark = m9_2plus_fark = iy_berabere_say = 0
    t_ortaklar, o_ortaklar = set(), set()

    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        r_t = _takim_mac_sonucu(m, team_id)
        if r_t:
            t_ortaklar.add(r_t["opp_id"])
        r_o = _takim_mac_sonucu(m, opp_team_id)
        if r_o:
            o_ortaklar.add(r_o["opp_id"])

    ortak_idler = t_ortaklar & o_ortaklar

    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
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
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
            continue
        sc = m.get("score", {})
        ht, ft = sc.get("halfTime", {}), sc.get("fullTime", {})
        h_ht, a_ht = ht.get("home"), ht.get("away")
        h_ft, a_ft = ft.get("home"), ft.get("away")
        if None in (h_ht, a_ht, h_ft, a_ft):
            continue
        h_id, a_id = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
        if team_id == h_id:
            t_ht, o_ht = h_ht, a_ht
        elif team_id == a_id:
            t_ht, o_ht = a_ht, h_ht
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

    return {
        "toplam": toplam,
        "iy_0": iy_0,
        "iy_onde": iy_onde,
        "iy_geride": iy_geride,
        "iy_onde_oran": round((iy_onde / toplam * 100.0) if toplam > 0 else 0.0, 1),
        "iy_gf_avg": round((iy_gf_toplam / toplam) if toplam > 0 else 0.0, 2),
        "iy_ga_avg": round((iy_ga_toplam / toplam) if toplam > 0 else 0.0, 2),
    }


def _ortak_rakip_ilk4_analizi(comp_matches, team_id, opp_team_id, referans_tarih=None):
    t_all, o_all = {}, {}
    for m in comp_matches:
        if m.get("status") != "FINISHED" or not _mac_tarihi_once_veya_esit_mi(m, referans_tarih):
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


def _uc_adimli_karar_motoru(a_label, b_label, h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg, h_m5, a_m5, h_m8, h_m9, a_m8, a_m9, h_iy_stat, a_iy_stat):
    m3_ga_fark = abs(h_ga_avg - a_ga_avg)
    m3_gf_fark = abs(h_gf_avg - a_gf_avg)
    beraberlik_adayi_020 = m3_ga_fark <= 0.20

    if beraberlik_adayi_020:
        adim1_baslik, adim1_renk, adim1_bg = "BERABERLİK ADAYI (0.20 Fark Kuralı Aktif)", "#f59e0b", "rgba(245, 158, 11, 0.14)"
    else:
        adim1_baslik, adim1_renk, adim1_bg = "TARAF MAÇI / YENEN-YENİLEN ADAYI (0.20 Fark Aşıldı)", "#38bdf8", "rgba(56, 189, 248, 0.14)"
    adim1_detay = f"Yenilen Gol Ort: {a_label} {h_ga_avg:.2f} vs {b_label} {a_ga_avg:.2f} | Fark: {m3_ga_fark:.2f}"

    m5_ustun = "A" if h_m5 > a_m5 else ("B" if a_m5 > h_m5 else "ESIT")
    m3_skor_a = (1 if h_gf_avg > a_gf_avg else 0) + (1 if h_ga_avg < a_ga_avg else 0)
    m3_skor_b = (1 if a_gf_avg > h_gf_avg else 0) + (1 if a_ga_avg < h_ga_avg else 0)
    m3_ustun = "A" if m3_skor_a > m3_skor_b else ("B" if m3_skor_b > m3_skor_a else "ESIT")

    if m5_ustun == "A" and m3_ustun == "A":
        adim2_baslik, adim2_renk = f"AĞIR BASAN: {a_label} (Tam Uyum: M5 + M3)", "#34d399"
    elif m5_ustun == "B" and m3_ustun == "B":
        adim2_baslik, adim2_renk = f"AĞIR BASAN: {b_label} (Tam Uyum: M5 + M3)", "#34d399"
    elif m5_ustun in ("A", "B"):
        adim2_baslik, adim2_renk = f"ÖNE ÇIKAN: {a_label if m5_ustun == 'A' else b_label} (M5 Önde)", "#fbbf24"
    elif m3_ustun in ("A", "B"):
        adim2_baslik, adim2_renk = f"ÖNE ÇIKAN: {a_label if m3_ustun == 'A' else b_label} (M3 Üstün)", "#fbbf24"
    else:
        adim2_baslik, adim2_renk = "TAM DENGE (M5 ve M3 Eşit)", "#94a3b8"
    adim2_detay = f"M5 Ortak Rakip: {a_label} (+{h_m5}) vs {b_label} (+{a_m5}) | M3 Atılan Fark: {m3_gf_fark:.2f}"

    h_iy_oran, a_iy_oran = h_iy_stat["iy_onde_oran"], a_iy_stat["iy_onde_oran"]
    h_iy1_35, a_iy1_35 = h_iy_oran >= 35.0, a_iy_oran >= 35.0
    iy_gol_ort_fark = abs(h_iy_stat["iy_gf_avg"] - a_iy_stat["iy_gf_avg"])
    destek_a = (1 if h_m5 > a_m5 else 0) + m3_skor_a + (1 if (h_m8 + h_m9) > (a_m8 + a_m9) else 0)
    destek_b = (1 if a_m5 > h_m5 else 0) + m3_skor_b + (1 if (a_m8 + a_m9) > (h_m8 + h_m9) else 0)
    ikinci_yari_hak_eden = a_label if destek_a >= destek_b else b_label
    guclu_uyum = abs(destek_a - destek_b) >= 2

    if h_iy1_35 and a_iy1_35:
        kisa_tahmin = f"(Tahmini) İY: Gol Dengesiz ({iy_gol_ort_fark:.2f}) | 2Y: {'0' if beraberlik_adayi_020 else ikinci_yari_hak_eden}"
    elif h_iy1_35:
        kisa_tahmin = f"(Tahmini) İY: {a_label} | 2Y: {'0' if beraberlik_adayi_020 else ikinci_yari_hak_eden}"
    elif a_iy1_35:
        kisa_tahmin = f"(Tahmini) İY: {b_label} | 2Y: {'0' if beraberlik_adayi_020 else ikinci_yari_hak_eden}"
    else:
        kisa_tahmin = f"(Tahmini) İY: 0 | 2Y: {'0' if beraberlik_adayi_020 else ikinci_yari_hak_eden}"

    sinyal_seviyesi = "GÜÇLÜ" if guclu_uyum else "ZAYIF"
    sinyal_etiketi = f"SİNYAL: {sinyal_seviyesi}"
    adim3_renk = "#34d399" if guclu_uyum else "#fbbf24"
    adim3_detay = f"İY Galibiyet (>=%35): {a_label} %{h_iy_oran} | {b_label} %{a_iy_oran}"

    return {
        "adim1_baslik": adim1_baslik, "adim1_detay": adim1_detay, "adim1_renk": adim1_renk, "adim1_bg": adim1_bg,
        "adim2_baslik": adim2_baslik, "adim2_detay": adim2_detay, "adim2_renk": adim2_renk,
        "adim3_baslik": f"{kisa_tahmin} [{sinyal_etiketi}]", "adim3_detay": adim3_detay, "adim3_renk": adim3_renk,
        "kisa_tahmin": kisa_tahmin, "sinyal_etiketi": sinyal_etiketi,
    }


def _satir_renklendir_html(satir):
    esc = html.escape(satir)
    return f'<div style="padding:8px 12px;margin-bottom:7px;border-radius:6px;background:rgba(30,41,59,.55);border-left:3px solid #38bdf8;color:#e2e8f0;font-size:13px;">{esc}</div>'


def hucre1_analiz(ev_girisi, dep_girisi, hedef_tarih, hafta_girisi, tespit_lig, mac, comp_matches, table, cfg):
    hafta_no = hafta_girisi if hafta_girisi > 0 else mac.get("matchday", 0)
    home_info, away_info = mac.get("homeTeam", {}), mac.get("awayTeam", {})
    home_id, away_id = home_info.get("id"), away_info.get("id")
    a_label, b_label = f"A: {home_info.get('name', ev_girisi)}", f"B: {away_info.get('name', dep_girisi)}"

    row_map = {r.get("team", {}).get("id"): r for r in table}
    h_row, a_row = row_map.get(home_id, {}), row_map.get(away_id, {})
    h_pos, a_pos = h_row.get("position", 99), a_row.get("position", 99)
    h_played, a_played = max(1, h_row.get("playedGames", 1)), max(1, a_row.get("playedGames", 1))
    h_won, a_won = h_row.get("won", 0), a_row.get("won", 0)
    h_draw, a_draw = h_row.get("draw", 0), a_row.get("draw", 0)
    h_gf_avg, a_gf_avg = (h_row.get("goalsFor", 0) or 0) / h_played, (a_row.get("goalsFor", 0) or 0) / a_played
    h_ga_avg, a_ga_avg = (h_row.get("goalsAgainst", 0) or 0) / h_played, (a_row.get("goalsAgainst", 0) or 0) / a_played

    puan_ev = puan_ber = puan_dep = 100.0
    detaylar = [f"M1: Saha avantaji -> {a_label} (+1)"]
    puan_ev += 1.0
    if abs(h_pos - a_pos) > 5:
        if h_pos < a_pos:
            puan_ev += 1.0
            detaylar.append(f"M1: Sira farki > 5 ({h_pos} vs {a_pos}) -> {a_label} (+1)")
        else:
            puan_dep += 1.0
            detaylar.append(f"M1: Sira farki > 5 ({a_pos} vs {h_pos}) -> {b_label} (+1)")
    if h_draw != a_draw:
        if h_draw > a_draw:
            puan_ev += 1.0
        else:
            puan_dep += 1.0
        detaylar.append(f"M2: Beraberlik ({h_draw} vs {a_draw})")
    detaylar.append(f"M3: Gol ortalamasi A {h_gf_avg:.2f}/{h_ga_avg:.2f} vs B {a_gf_avg:.2f}/{a_ga_avg:.2f}")

    h_m8, h_m9, h_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, home_id, away_id, hedef_tarih)
    a_m8, a_m9, a_iy_b = _sezon_ortak_rakip_iy_berabere_galibiyet(comp_matches, away_id, home_id, hedef_tarih)
    _, h_ort, a_ort = _ortak_rakip_ilk4_analizi(comp_matches, home_id, away_id, hedef_tarih)
    h_m5, a_m5 = h_ort["puan"], a_ort["puan"]
    puan_ev += h_m5 + h_m8 + h_m9
    puan_dep += a_m5 + a_m8 + a_m9
    detaylar.append(f"M5: Ortak rakip puan {a_label} +{h_m5} | {b_label} +{a_m5}")

    h_son_n = _son_n_mac_form(comp_matches, home_id, cfg["son_n_mac"], hedef_tarih)
    a_son_n = _son_n_mac_form(comp_matches, away_id, cfg["son_n_mac"], hedef_tarih)
    prob = _olasilik_ve_xg_hesapla(h_row, a_row, h_son_n, a_son_n, cfg["form_agirligi"], cfg)
    karar = _uc_adimli_karar_motoru(
        a_label, b_label, h_gf_avg, a_gf_avg, h_ga_avg, a_ga_avg, h_m5, a_m5, h_m8, h_m9, a_m8, a_m9,
        _sezon_iy_2y_istatistik(comp_matches, home_id, hedef_tarih),
        _sezon_iy_2y_istatistik(comp_matches, away_id, hedef_tarih),
    )

    a_son2_ev = _son_iki_saha_maci(comp_matches, home_id, "ev", hedef_tarih)
    a_son2_dep = _son_iki_saha_maci(comp_matches, home_id, "dep", hedef_tarih)
    b_son2_ev = _son_iki_saha_maci(comp_matches, away_id, "ev", hedef_tarih)
    b_son2_dep = _son_iki_saha_maci(comp_matches, away_id, "dep", hedef_tarih)

    html_pano = f"""
    <div style="margin:14px 0;padding:18px;background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:14px;">
      <div style="font-weight:700;margin-bottom:8px;">{html.escape(a_label)} vs {html.escape(b_label)} | Lig: {html.escape(str(tespit_lig))} | Hafta: {hafta_no}</div>
      <div style="margin-bottom:10px;">Puan: Ev {puan_ev:.1f} | Ber {puan_ber:.1f} | Dep {puan_dep:.1f} | Poisson: %{prob['p_ev']} / %{prob['p_ber']} / %{prob['p_dep']} | xG: {prob['xg_ev']} - {prob['xg_dep']}</div>
      <div style="padding:10px;background:#1e293b;border-left:4px solid {karar['adim3_renk']};border-radius:8px;margin-bottom:12px;">{html.escape(karar['adim3_baslik'])}</div>
      {''.join(_satir_renklendir_html(d) for d in detaylar)}
      <div style="font-size:12px;color:#cbd5e1;margin-top:8px;">Son 2 Ev/Dep A: {' / '.join(a_son2_ev + a_son2_dep)} | B: {' / '.join(b_son2_ev + b_son2_dep)}</div>
    </div>
    """
    return home_id, away_id, a_label, b_label, html_pano


def hucre2_analiz(comp_matches, hedef_tarih, home_id, away_id, a_label, b_label):
    ortak_say, h_ort, a_ort = _ortak_rakip_ilk4_analizi(comp_matches, home_id, away_id, hedef_tarih)
    satirlar = [
        f"M5 (Ortak Rakip): {ortak_say} rakip | {a_label}: {h_ort['mac_say']} mac ({h_ort['puan']}p) | {b_label}: {a_ort['mac_say']} mac ({a_ort['puan']}p)",
        f"M5->3: Ortak rakip gol ort {a_label}: {h_ort['ort_gf']:.2f}/{h_ort['ort_ga']:.2f} vs {b_label}: {a_ort['ort_gf']:.2f}/{a_ort['ort_ga']:.2f}",
    ]
    return f"""
    <div style="margin:14px 0;padding:18px;background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:14px;">
      <div style="font-weight:700;color:#38bdf8;margin-bottom:8px;">2. BÖLÜM — ORTAK RAKİP DERİN ANALİZİ</div>
      {''.join(_satir_renklendir_html(s) for s in satirlar)}
    </div>
    """


def calistir(cfg):
    ev_girisi, dep_girisi = _takim_ikilisi_ayir(cfg["takim_ikilisi"])
    hedef_tarih = _tarih_parse(cfg["tarih"])
    mac, tespit_lig, _ = _mac_ve_lig_bul(API_KEY, cfg["lig_kodu"], ev_girisi, dep_girisi, hedef_tarih)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_st = pool.submit(_api_get, API_KEY, f"/competitions/{tespit_lig}/standings")
        f_mt = pool.submit(_api_get, API_KEY, f"/competitions/{tespit_lig}/matches")
        standings_data = f_st.result()
        comp_matches = f_mt.result().get("matches", [])

    raw_table = next((st.get("table", []) for st in standings_data.get("standings", []) if st.get("type") == "TOTAL"), [])
    table = _tarihe_gore_tablo_olustur(comp_matches, raw_table, hedef_tarih)

    home_id, away_id, a_label, b_label, html_pano = hucre1_analiz(
        ev_girisi, dep_girisi, hedef_tarih, cfg["hafta"], tespit_lig, mac, comp_matches, table, cfg
    )
    return html_pano + hucre2_analiz(comp_matches, hedef_tarih, home_id, away_id, a_label, b_label)


HTML_PAGE = """<!doctype html>
<html lang="tr">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Mac Analiz v2</title></head>
<body style="font-family:system-ui,sans-serif;background:#0b1220;color:#f8fafc;padding:16px;">
  <div style="max-width:860px;margin:0 auto;background:#111827;border:1px solid #334155;border-radius:14px;padding:18px;">
    <h2>Mac Analiz v2</h2>
    <form method="post">
      <input type="text" name="takim_ikilisi" value="{{ form.takim_ikilisi }}" required style="width:100%;padding:10px;margin-bottom:8px;">
      <input type="text" name="lig_kodu" value="{{ form.lig_kodu }}" style="width:100%;padding:10px;margin-bottom:8px;">
      <input type="text" name="tarih" value="{{ form.tarih }}" style="width:100%;padding:10px;margin-bottom:8px;">
      <button type="submit" style="width:100%;padding:12px;background:#16a34a;color:#fff;border:0;border-radius:8px;font-weight:700;">Analiz Et</button>
    </form>
    {% if error %}<div style="margin-top:12px;color:#fecaca;">{{ error }}</div>{% endif %}
    {% if sonuc_html %}{{ sonuc_html | safe }}{% endif %}
  </div>
</body>
</html>
"""


@app.route("/", methods=["GET", "POST"])
def index():
    form = {"takim_ikilisi": "Bolton /wrexham", "lig_kodu": "AUTO", "tarih": "11.12.2026", "hafta": 0, "son_n_mac": 5, "form_agirligi": 0.7, "ev_yuksek_hat": False, "ev_hizli_gecis": True, "dep_yuksek_hat": True, "dep_hizli_gecis": False, "ev_savunma_eksik": 0.05, "dep_savunma_eksik": 0.10}
    sonuc_html = error = None
    if request.method == "POST":
        form["takim_ikilisi"] = request.form.get("takim_ikilisi", form["takim_ikilisi"])
        form["lig_kodu"] = request.form.get("lig_kodu", form["lig_kodu"])
        form["tarih"] = request.form.get("tarih", form["tarih"])
        try:
            sonuc_html = calistir(form)
        except Exception as exc:
            error = f"{type(exc).__name__}: {html.escape(str(exc))}"
    return render_template_string(HTML_PAGE, form=form, sonuc_html=sonuc_html, error=error)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))
