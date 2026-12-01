"""
Recupera cortes de uma live que já passou (ou de um buraco em que o sistema ficou parado),
usando os CLIPES que os próprios espectadores criaram na Twitch (API oficial) como sinal de momento bom.

  python vod.py nome_do_canal 18:15 21:00          # intervalo de hoje, horário local
  python vod.py nome_do_canal 18:15 21:00 --top 12 --dia 2026-11-20

Para cada clipe mais visto no intervalo: baixa do VOD o trecho [início-45s, fim+15s] e salva
como corte cru em clips/<dia>/, no mesmo formato do clipador.py.
Precisa do twitch.env com as chaves de um app da Twitch (veja twitch.env.exemplo).
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))


def twitch():
    env = {}
    caminho = os.path.join(BASE, "twitch.env")
    if not os.path.exists(caminho):
        raise FileNotFoundError("falta o twitch.env: copie twitch.env.exemplo e preencha com as chaves do seu app da Twitch")
    for ln in open(caminho, encoding="utf-8"):
        if "=" in ln and not ln.startswith("#"):
            k, v = ln.strip().split("=", 1)
            env[k] = v.strip()
    data = urllib.parse.urlencode({"client_id": env["TWITCH_CLIENT_ID"], "client_secret": env["TWITCH_CLIENT_SECRET"],
                                   "grant_type": "client_credentials"}).encode()
    tok = json.loads(urllib.request.urlopen("https://id.twitch.tv/oauth2/token", data=data, timeout=20).read())
    headers = {"Client-ID": env["TWITCH_CLIENT_ID"], "Authorization": "Bearer " + tok["access_token"]}

    def get(path, **params):
        url = "https://api.twitch.tv/helix/" + path + "?" + urllib.parse.urlencode(params, doseq=True)
        return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20).read())
    return get


def _trecho_hls(m3u8, inicio, dur, destino):
    """VOD da Twitch (inclusive de live ainda em andamento): lê a lista de pedaços .ts, baixa só os que
    cobrem [inicio, inicio+dur] e recorta com ffmpeg. Evita o ffmpeg tratar a VOD como live e travar."""
    base = m3u8.rsplit("/", 1)[0] + "/"
    texto = urllib.request.urlopen(m3u8, timeout=30).read().decode("utf-8", "ignore")
    t, pedacos, durs, init = 0.0, [], None, None
    for ln in texto.splitlines():
        if ln.startswith("#EXT-X-MAP:") and 'URI="' in ln:
            u = ln.split('URI="', 1)[1].split('"', 1)[0]
            init = u if u.startswith("http") else base + u
        elif ln.startswith("#EXTINF:"):
            durs = float(ln[8:].split(",")[0])
        elif ln and not ln.startswith("#") and durs is not None:
            if t + durs >= inicio and t <= inicio + dur:
                pedacos.append((t, ln if ln.startswith("http") else base + ln))
            t += durs
            durs = None
    if not pedacos:
        return False
    tmp_ts = destino + ".ts"
    with open(tmp_ts, "wb") as out:
        if init:  # VOD em fMP4: o cabeçalho vem antes dos pedaços
            out.write(urllib.request.urlopen(init, timeout=60).read())
        for _, u in pedacos:
            out.write(urllib.request.urlopen(u, timeout=60).read())
    desloc = inicio - pedacos[0][0]
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{desloc:.2f}", "-i", tmp_ts,
                    "-t", str(dur), "-c", "copy", "-movflags", "+faststart", destino],
                   capture_output=True, text=True, timeout=300)
    os.remove(tmp_ts)
    return os.path.exists(destino) and os.path.getsize(destino) > 100000


def baixar_trecho(url, inicio, dur, destino):
    """Pega o link direto do VOD (yt-dlp -g) e recorta com ffmpeg, que pula direto pro ponto (rápido)."""
    fmt = "best" if "twitch.tv" in url else "bv*[height<=1080]+ba/b"
    r = subprocess.run(["yt-dlp", "--no-warnings", "-g", "-f", fmt, url],
                       capture_output=True, text=True)
    links = [l for l in r.stdout.split() if l.startswith("http")]
    if not links:
        return False
    if "twitch.tv" in url and ".m3u8" in links[0]:
        return _trecho_hls(links[0], inicio, dur, destino)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for l in links:
        cmd += ["-ss", str(inicio), "-i", l]
    for i in range(len(links)):
        cmd += ["-map", f"{i}"]
    cmd += ["-t", str(dur), "-c", "copy", "-movflags", "+faststart", destino]
    subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    return os.path.exists(destino) and os.path.getsize(destino) > 100000


def utc(hhmm, dia):
    local = dt.datetime.combine(dia, dt.time.fromisoformat(hhmm)).astimezone()
    return local.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main():
    import functools, builtins
    builtins.print = functools.partial(builtins.print, flush=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("canal")
    ap.add_argument("inicio")
    ap.add_argument("fim")
    ap.add_argument("--dia", default=dt.date.today().isoformat())
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--antes", type=int, default=45)
    ap.add_argument("--depois", type=int, default=15)
    a = ap.parse_args()
    dia = dt.date.fromisoformat(a.dia)
    get = twitch()
    uid = get("users", login=a.canal)["data"][0]["id"]
    clips, cursor = [], None
    while True:
        p = {"broadcaster_id": uid, "started_at": utc(a.inicio, dia), "ended_at": utc(a.fim, dia), "first": 100}
        if cursor:
            p["after"] = cursor
        r = get("clips", **p)
        clips += r["data"]
        cursor = r.get("pagination", {}).get("cursor")
        if not cursor or len(clips) >= 500:
            break
    clips = [c for c in clips if c.get("video_id") and c.get("vod_offset") is not None]
    clips.sort(key=lambda c: -c["view_count"])
    escolhidos = []
    for c in clips:  # um corte por momento: ignora clipes do mesmo trecho
        if all(abs(c["vod_offset"] - e["vod_offset"]) > 60 for e in escolhidos):
            escolhidos.append(c)
        if len(escolhidos) >= a.top:
            break
    print(f"{len(clips)} clipes no intervalo; baixando os {len(escolhidos)} momentos mais vistos")
    pasta = os.path.join(BASE, "clips", dia.isoformat())
    os.makedirs(pasta, exist_ok=True)
    for c in escolhidos:
        ini = max(0, c["vod_offset"] - a.antes)
        fim = c["vod_offset"] + c["duration"] + a.depois
        criado = dt.datetime.fromisoformat(c["created_at"].replace("Z", "+00:00")).astimezone()
        nome = f"{criado:%H%M%S}_{a.canal}_score{min(999, c['view_count'])}"
        destino = os.path.join(pasta, nome + ".mp4")
        if os.path.exists(destino):
            continue
        tmp = destino + ".baixando.mp4"
        if not baixar_trecho(f"https://www.twitch.tv/videos/{c['video_id']}", ini, fim - ini, tmp):
            print("falhou:", c["title"])
            continue
        json.dump({"canal": a.canal, "tipo": "vod", "antes": a.antes, "hora_pico": f"{criado:%H:%M:%S}",
                   "score": c["view_count"], "mais_repetidas": [[f"título do clipe feito pelo público: {c['title']}",
                                                                 c["view_count"]]],
                   "amostra": [], "clipe_twitch": c["url"]},
                  open(os.path.join(pasta, nome + ".json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        os.replace(tmp, destino)
        print(f"ok {nome}  ({c['view_count']} views)  {c['title']}")


if __name__ == "__main__":
    main()
