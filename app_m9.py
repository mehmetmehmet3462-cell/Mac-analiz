from datetime import datetime, timedelta
import html
import math
import os
from flask import Flask, request
import requests

app = Flask(__name__)

BASE_URL = "https://api.football-data.org/v4"
DEFAULT_API_KEY = os.environ.get("FOOTBALL_API_KEY", "6b0a71bd98f343359c26266972effd19")


def _api_get(api_key, endpoint, params=None):
    key = (api_key or "").strip()
    if not key:
        raise ValueError("API_KEY bos olamaz.")
    resp = requests.get(
        f"{BASE_URL}{endpoint}",
        headers={"X-Auth-Token": key},
        params=params,
        timeout=20,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"API HTTP {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def _ayir(ikili):
    parcalar = [p.strip() for p in (ikili or "").replace(" - ", "/").replace("-", "/").split("/") if p.strip()]
    if len(parcalar) < 2:
        raise ValueError("Mac formati 'Ev / Dep' olmali.")
    return parcalar[0], parcalar[1]


def _tarih_parse(s):
    s = (s or "").strip()
    if len(s.split(".")) == 2:
        s = f"{s}.2026"
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError("Gecersiz tarih.")


def _eslesir(a, b):
    a, b = (a or "").lower().strip(), (b or "").lower().strip()
    return bool(b) and (b in a or a in b)


def _mac_bul(api_key, lig, ev, dep, hedef_tarih):
    d_from = (hedef_tarih - timedelta(days=2)).isoformat()
    d_to = (hedef_tarih + timedelta(days=2)).isoformat()
    kod = (lig or "AUTO").strip().upper()
    endpoint = f"/competitions/{kod}/matches" if kod and kod != "AUTO" else "/matches"
    maclar = _api_get(api_key, endpoint, {"dateFrom": d_from, "dateTo": d_to}).get("matches", [])
    for m in maclar:
        hn = m.get("homeTeam", {}).get("name", "")
        an = m.get("awayTeam", {}).get("name", "")
        if _eslesir(hn, ev) and _eslesir(an, dep):
            return m, m.get("competition", {}).get("code") or kod
    for m in maclar:
        hn = m.get("homeTeam", {}).get("name", "")
        an = m.get("awayTeam", {}).get("name", "")
        if _eslesir(hn, ev) or _eslesir(an, dep):
            return m, m.get("competition", {}).get("code") or kod
    raise ValueError("Mac bulunamadi.")


def _once_mi(m, ref):
    if not ref or not m.get("utcDate"):
        return True
    try:
        return datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00")).date() <= ref
    except ValueError:
        return True


def _tablo_kur(matches, ref):
    t = {}
    for m in matches:
        if m.get("status") != "FINISHED" or not _once_mi(m, ref):
            continue
        ft = m.get("score", {}).get("fullTime", {})
        hg, ag = ft.get("home"), ft.get("away")
        if None in (hg, ag):
            continue
        h, a = m.get("homeTeam", {}), m.get("awayTeam", {})
        hid, aid = h.get("id"), a.get("id")
        if None in (hid, aid):
            continue
        for tid, info in ((hid, h), (aid, a)):
            t.setdefault(tid, {"team": info, "playedGames": 0, "won": 0, "draw": 0, "lost": 0, "goalsFor": 0, "goalsAgainst": 0, "points": 0})
        t[hid]["playedGames"] += 1
        t[aid]["playedGames"] += 1
        t[hid]["goalsFor"] += hg
        t[hid]["goalsAgainst"] += ag
        t[aid]["goalsFor"] += ag
        t[aid]["goalsAgainst"] += hg
        if hg > ag:
            t[hid]["won"] += 1; t[hid]["points"] += 3; t[aid]["lost"] += 1
        elif ag > hg:
            t[aid]["won"] += 1; t[aid]["points"] += 3; t[hid]["lost"] += 1
        else:
            t[hid]["draw"] += 1; t[aid]["draw"] += 1; t[hid]["points"] += 1; t[aid]["points"] += 1
    sirali = sorted(t.values(), key=lambda r: (r["points"], r["goalsFor"] - r["goalsAgainst"], r["goalsFor"]), reverse=True)
    for i, r in enumerate(sirali, 1):
        r["position"] = i
    return sirali


def _sonuc(m, tid):
    if m.get("status") != "FINISHED":
        return None
    ft = m.get("score", {}).get("fullTime", {})
    hg, ag = ft.get("home"), ft.get("away")
    if None in (hg, ag):
        return None
    hid, aid = m.get("homeTeam", {}).get("id"), m.get("awayTeam", {}).get("id")
    if tid == hid:
        gf, ga, opp = hg, ag, aid
    elif tid == aid:
        gf, ga, opp = ag, hg, hid
    else:
        return None
    return {"s": "W" if gf > ga else ("D" if gf == ga else "L"), "gf": gf, "ga": ga, "opp": opp}


def _poisson(k, lam):
    return (math.exp(-lam) * (lam ** k)) / math.factorial(k)


def _m9_pano_html(api_key, ikili, tarih_str, lig_kodu, hafta_girisi, son_n=5, form_w=0.7):
    ev_g, dep_g = _ayir(ikili)
    ref = _tarih_parse(tarih_str)
    mac, lig = _mac_bul(api_key, lig_kodu, ev_g, dep_g, ref)
    matches = _api_get(api_key, f"/competitions/{lig}/matches").get("matches", [])
    table = _tablo_kur(matches, ref)
    row_map = {r["team"]["id"]: r for r in table}

    hid = mac["homeTeam"]["id"]
    aid = mac["awayTeam"]["id"]
    a_lbl = f"A: {mac['homeTeam']['name']}"
    b_lbl = f"B: {mac['awayTeam']['name']}"
    hafta = hafta_girisi if hafta_girisi > 0 else mac.get("matchday", 0)

    hr, ar = row_map.get(hid, {}), row_map.get(aid, {})
    hp, ap = max(1, hr.get("playedGames", 1)), max(1, ar.get("playedGames", 1))
    hpos, apos = hr.get("position", 99), ar.get("position", 99)
    hd, ad = hr.get("draw", 0), ar.get("draw", 0)
    hw, aw = hr.get("won", 0), ar.get("won", 0)
    hgf, agf = hr.get("goalsFor", 0), ar.get("goalsFor", 0)
    hga, aga = hr.get("goalsAgainst", 0), ar.get("goalsAgainst", 0)

    hgf_a, agf_a = hgf / hp, agf / ap
    hga_a, aga_a = hga / hp, aga / ap

    pe = pb = pd = 100.0
    m_lines = [f"M1: Saha avantaji -> {a_lbl} (+1)"]
    pe += 1.0
    if abs(hpos - apos) > 5:
        if hpos < apos:
            pe += 1.0; m_lines.append(f"M1: Sira farki > 5 ({hpos} vs {apos}) -> {a_lbl} (+1)")
        else:
            pd += 1.0; m_lines.append(f"M1: Sira farki > 5 ({apos} vs {hpos}) -> {b_lbl} (+1)")
    if hd != ad:
        if hd > ad: pe += 1.0; m_lines.append(f"M2: Beraberlik ({hd} vs {ad}) -> {a_lbl} (+1)")
        else: pd += 1.0; m_lines.append(f"M2: Beraberlik ({ad} vs {hd}) -> {b_lbl} (+1)")
    if hgf_a != agf_a:
        if hgf_a > agf_a: pe += 1.0; m_lines.append(f"M3: Atilan ort ({hgf_a:.2f} vs {agf_a:.2f}) -> {a_lbl} (+1)")
        else: pd += 1.0; m_lines.append(f"M3: Atilan ort ({agf_a:.2f} vs {hgf_a:.2f}) -> {b_lbl} (+1)")
    if hga_a != aga_a:
        if hga_a < aga_a: pe += 1.0; m_lines.append(f"M3: Yenilen ort ({hga_a:.2f} vs {aga_a:.2f}) -> {a_lbl} (+1)")
        else: pd += 1.0; m_lines.append(f"M3: Yenilen ort ({aga_a:.2f} vs {hga_a:.2f}) -> {b_lbl} (+1)")
    if abs(hp - ap) <= 1 and abs(hga - aga) >= 4:
        m_lines.append(f"M4: Defans farki ({hga} vs {aga})")

    def ortak_puan(t1, t2):
        m1, m2 = {}, {}
        for m in matches:
            if not _once_mi(m, ref): continue
            r1, r2 = _sonuc(m, t1), _sonuc(m, t2)
            if r1: m1.setdefault(r1["opp"], []).append(r1["s"])
            if r2: m2.setdefault(r2["opp"], []).append(r2["s"])
        ort = set(m1) & set(m2)
        pts = sum(3 if s == "W" else (2 if s == "D" else 0) for o in ort for s in m1[o])
        return pts, len(ort), ort

    hm5, h_ort_say, h_ort = ortak_puan(hid, aid)
    am5, a_ort_say, _ = ortak_puan(aid, hid)
    pe += hm5; pd += am5
    m_lines.append(f"M5 ({a_lbl}): {h_ort_say} ortak rakip (+{hm5})")
    m_lines.append(f"M5 ({b_lbl}): {a_ort_say} ortak rakip (+{am5})")

    if abs(hw - aw) > 2 and abs(hd - ad) > 2:
        if hw > aw and hd > ad: pe += 2.0; m_lines.append(f"M6: G ve B farki > 2 -> {a_lbl} (+2)")
        elif aw > hw and ad > hd: pd += 2.0; m_lines.append(f"M6: G ve B farki > 2 -> {b_lbl} (+2)")

    for tid, lbl, pos, d_cnt, ga_a, is_h in [(hid, a_lbl, hpos, hd, hga_a, True), (aid, b_lbl, apos, ad, aga_a, False)]:
        uyg = sum(1 for r in table if r["position"] < pos and d_cnt > r["draw"] and ga_a < (r["goalsAgainst"] / max(1, r["playedGames"])))
        if uyg >= 2:
            if is_h: pe += 1.0
            else: pd += 1.0
            m_lines.append(f"M7: Ustteki {uyg} takima gore ustun -> {lbl} (+1)")

    def iy_m8_m9(tid, ort):
        m8 = m9 = iy_b = 0
        for m in matches:
            if m.get("status") != "FINISHED" or not _once_mi(m, ref): continue
            sc = m.get("score", {})
            ht, ft = sc.get("halfTime", {}), sc.get("fullTime", {})
            if None in (ht.get("home"), ht.get("away"), ft.get("home"), ft.get("away")): continue
            h_id, a_id = m["homeTeam"]["id"], m["awayTeam"]["id"]
            if tid == h_id and a_id in ort:
                t_ht, o_ht, t_ft, o_ft = ht["home"], ht["away"], ft["home"], ft["away"]
            elif tid == a_id and h_id in ort:
                t_ht, o_ht, t_ft, o_ft = ht["away"], ht["home"], ft["away"], ft["home"]
            else:
                continue
            if t_ht == o_ht:
                iy_b += 1
                if t_ft > o_ft:
                    if t_ft - o_ft == 1: m8 += 1
                    elif t_ft - o_ft >= 2: m9 += 1
        return m8, m9, iy_b

    hm8, hm9, h_iyb = iy_m8_m9(hid, h_ort)
    am8, am9, a_iyb = iy_m8_m9(aid, h_ort)
    pe += hm8 + hm9; pd += am8 + am9
    m_lines.append(f"M8/M9 ({a_lbl}): IY ber {h_iyb} -> {hm8}:{hm9}")
    m_lines.append(f"M8/M9 ({b_lbl}): IY ber {a_iyb} -> {am8}:{am9}")

    # Poisson / xG
    lig_ort = max(0.8, (hgf_a + agf_a) / 2.0)
    lam_h = max(0.15, ((hgf_a * aga_a) / lig_ort) * (1.0 + 0.10))
    lam_a = max(0.15, ((agf_a * hga_a) / lig_ort) * (1.0 + 0.05))
    ph = pber = pa = 0.0
    for g1 in range(7):
        for g2 in range(7):
            pr = _poisson(g1, lam_h) * _poisson(g2, lam_a)
            if g1 > g2: ph += pr
            elif g1 == g2: pber += pr
            else: pa += pr
    tot = max(1e-9, ph + pber + pa)

    # 3 adimli karar
    ga_fark = abs(hga_a - aga_a)
    karar1 = "BERABERLIK ADAYI (0.20)" if ga_fark <= 0.20 else "TARAF MACI (0.20 Asildi)"
    if hm5 > am5 and hgf_a >= agf_a: karar2 = f"AGIR BASAN: {a_lbl}"
    elif am5 > hm5 and agf_a >= hgf_a: karar2 = f"AGIR BASAN: {b_lbl}"
    elif hm5 >= am5: karar2 = f"ONE CIKAN: {a_lbl}"
    else: karar2 = f"ONE CIKAN: {b_lbl}"
    karar3 = f"{'IY 0' if ga_fark <= 0.20 else 'MS/2Y'} | {karar2}"

    items = "".join(
        f'<div style="padding:7px 10px;margin:5px 0;background:#1e293b;border-left:3px solid #38bdf8;border-radius:6px;color:#e2e8f0;font-size:13px;">{html.escape(x)}</div>'
        for x in m_lines
    )

    return f"""
    <div style="max-width:960px;margin:14px auto;padding:18px;background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:12px;font-family:system-ui,sans-serif;">
      <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;border-bottom:1px solid #334155;padding-bottom:10px;margin-bottom:12px;">
        <strong>{html.escape(a_lbl)} vs {html.escape(b_lbl)}</strong>
        <span style="color:#94a3b8;font-size:12px;">Lig: {html.escape(str(lig))} | Hafta: {hafta} | {ref.strftime('%d.%m.%Y')}</span>
      </div>
      <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:12px;">
        <div style="background:#1e293b;padding:10px;border-radius:8px;border-left:3px solid #60a5fa;">EV PUAN: <b>{pe:.1f}</b></div>
        <div style="background:#1e293b;padding:10px;border-radius:8px;border-left:3px solid #fbbf24;">BER BAZ: <b>{pb:.1f}</b></div>
        <div style="background:#1e293b;padding:10px;border-radius:8px;border-left:3px solid #34d399;">DEP PUAN: <b>{pd:.1f}</b></div>
      </div>
      <div style="background:#1e293b;padding:12px;border-radius:8px;margin-bottom:12px;font-size:13px;">
        <div><b>1. Adim:</b> {html.escape(karar1)} (Fark: {ga_fark:.2f})</div>
        <div><b>2. Adim:</b> {html.escape(karar2)}</div>
        <div><b>3. Adim:</b> {html.escape(karar3)}</div>
        <div style="margin-top:6px;color:#38bdf8;">Poisson: %{ph/tot*100:.1f} / %{pber/tot*100:.1f} / %{pa/tot*100:.1f} | xG: {lam_h:.2f} - {lam_a:.2f}</div>
      </div>
      {items}
    </div>
    """


@app.route("/", methods=["GET"])
def index():
    mac = request.args.get("mac", "Bolton /wrexham")
    tarih = request.args.get("tarih", "11.12.2026")
    lig = request.args.get("lig", "AUTO")
    hafta = int(request.args.get("hafta", "0") or 0)

    form = f"""
    <form method="get" style="max-width:960px;margin:14px auto;display:flex;gap:8px;flex-wrap:wrap;font-family:system-ui,sans-serif;">
      <input name="mac" value="{html.escape(mac)}" style="flex:2;min-width:180px;padding:8px;border-radius:6px;border:1px solid #475569;background:#1e293b;color:#fff;">
      <input name="tarih" value="{html.escape(tarih)}" style="width:125px;padding:8px;border-radius:6px;border:1px solid #475569;background:#1e293b;color:#fff;">
      <input name="lig" value="{html.escape(lig)}" style="width:90px;padding:8px;border-radius:6px;border:1px solid #475569;background:#1e293b;color:#fff;">
      <input name="hafta" type="number" value="{hafta}" style="width:75px;padding:8px;border-radius:6px;border:1px solid #475569;background:#1e293b;color:#fff;">
      <button type="submit" style="padding:8px 16px;border-radius:6px;border:0;background:#2563eb;color:#fff;font-weight:700;">Analiz Et</button>
    </form>
    """
    try:
        pano = _m9_pano_html(DEFAULT_API_KEY, mac, tarih, lig, hafta)
    except Exception as e:
        pano = f'<div style="max-width:960px;margin:14px auto;padding:12px;background:#450a0a;color:#fecaca;border-radius:8px;">HATA: {html.escape(str(e))}</div>'
    return f"<!doctype html><html><head><meta charset='utf-8'><title>M9 Pano</title></head><body style='background:#020617;margin:0;padding:8px;'>{form}{pano}</body></html>"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
