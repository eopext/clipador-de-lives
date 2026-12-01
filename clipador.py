"""
Clipador de live: grava a live (Twitch, YouTube ou Kick) num buffer contínuo, lê o chat
e salva um corte sempre que o chat explode (pico de mensagens + "kkkk", KEKW etc).

Uso:
    python clipador.py nome_do_canal
    python clipador.py nome_do_canal --antes 45 --depois 15 --ratio 2.5
    python clipador.py nome_do_canal --so-categoria "minecraft|valorant"

Saída: clips/AAAA-MM-DD/HHMMSS_canal_scoreNN.mp4 (+ .json com as mensagens do pico)
Log de ritmo do chat (pra calibrar): logs/chat_<canal>_<data>.csv
Configuração opcional por canal (plataforma, url, antes, depois): canais.json — veja canais.exemplo.json
"""
import argparse
import collections
import datetime as dt
import glob
import json
import logging
import os
import random
import re
import socket
import statistics
import subprocess
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
SEG_LEN = 6  # segundos por pedaço do buffer

HYPE = re.compile(
    r"(k{4,}|kekw|omegalul|lul\b|lmao|icant|pog|poggers|monkas|"
    r"clip|clipa|clipe|corta|hah(a){2,}|rs{3,}|\bnoo+\b|caralh|meu deus|"
    r"jesus|wtf|gg\b|ahsu|asdf|"
    # vitrine / easter egg: o chat se impressiona com o JOGO, não só ri
    r"videogame|video game|goty|que isso|q isso|que jogo|lind[oa]|absurd|insano|surreal|"
    r"easter|detalhe|realista|\buau\b|\bwow\b|olha isso)",
    re.IGNORECASE,
)

log = logging.getLogger("clipador")


def setup_logging(canal):
    os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    fh = logging.FileHandler(os.path.join(BASE, "logs", f"clipador_{canal}.log"), encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)
    log.setLevel(logging.INFO)


# ---------------------------------------------------------------- gravação
class Gravador(threading.Thread):
    def __init__(self, canal, buf_dir, qualidade):
        super().__init__(daemon=True)
        self.canal, self.buf_dir, self.qualidade = canal, buf_dir, qualidade
        self.ffmpeg_log = open(os.path.join(BASE, "logs", f"ffmpeg_{canal}.log"), "a", encoding="utf-8")

    def run(self):
        while True:
            url = getattr(self, "url", None) or f"twitch.tv/{self.canal}"
            log.info("gravação: conectando em %s (%s)", url, self.qualidade)
            sl = subprocess.Popen(
                [sys.executable, "-m", "streamlink", "--stdout", "--loglevel", "warning",
                 url, self.qualidade],
                stdout=subprocess.PIPE, stderr=self.ffmpeg_log,
            )
            ff = subprocess.Popen(
                ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-i", "pipe:0",
                 "-map", "0", "-c", "copy", "-f", "segment", "-segment_time", str(SEG_LEN),
                 "-reset_timestamps", "1", "-strftime", "1",
                 os.path.join(self.buf_dir, "seg_%Y%m%d-%H%M%S.ts")],
                stdin=sl.stdout, stdout=subprocess.DEVNULL, stderr=self.ffmpeg_log,
            )
            sl.stdout.close()
            ff.wait()
            sl.kill()
            log.warning("gravação caiu (live offline?). Tentando de novo em 60s.")
            time.sleep(60)


def segmentos(buf_dir):
    out = []
    for p in glob.glob(os.path.join(buf_dir, "seg_*.ts")):
        try:
            t = dt.datetime.strptime(os.path.basename(p)[4:19], "%Y%m%d-%H%M%S").timestamp()
            out.append((t, p))
        except ValueError:
            pass
    return sorted(out)


def limpar_buffer(buf_dir, manter_seg):
    limite = time.time() - manter_seg
    for t, p in segmentos(buf_dir):
        if t < limite:
            try:
                os.remove(p)
            except OSError:
                pass  # ainda aberto pelo ffmpeg


def cortar(buf_dir, t0, t1, destino, so_audio=False):
    segs = segmentos(buf_dir)
    # pedaços que encostam em [t0, t1]; o último pedaço (em gravação) fica de fora
    usar = [(t, p) for t, p in segs[:-1] if t + SEG_LEN + 2 >= t0 and t <= t1]
    if not usar:
        log.error("corte: nenhum pedaço no buffer pra %s", destino)
        return False
    lista = destino + ".txt"
    with open(lista, "w", encoding="utf-8") as f:
        for _, p in usar:
            f.write(f"file '{p.replace(os.sep, '/')}'\n")
    inicio = max(0.0, t0 - usar[0][0])
    dur = t1 - max(t0, usar[0][0])
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
         "-i", lista, "-ss", f"{inicio:.2f}", "-t", f"{dur:.2f}",
         *(["-vn", "-c:a", "copy"] if so_audio else ["-c", "copy"]),
         "-movflags", "+faststart", destino],
        capture_output=True, text=True,
    )
    os.remove(lista)
    if r.returncode != 0:
        log.error("corte falhou: %s", r.stderr[-500:])
        return False
    return True


# ---------------------------------------------------------------- chat
class Chat(threading.Thread):
    def __init__(self, canal):
        super().__init__(daemon=True)
        self.canal = canal.lower()
        self.msgs = collections.deque()  # (tempo, usuario, texto)
        self.lock = threading.Lock()

    def run(self):
        while True:
            try:
                self._loop()
            except Exception as e:  # noqa: BLE001
                log.warning("chat caiu (%s). Reconectando em 5s.", e)
                time.sleep(5)

    def _loop(self):
        s = socket.create_connection(("irc.chat.twitch.tv", 6667), timeout=300)
        s.sendall(f"NICK justinfan{random.randint(10000, 99999)}\r\nJOIN #{self.canal}\r\n".encode())
        log.info("chat: conectado em #%s", self.canal)
        buf = ""
        while True:
            data = s.recv(65536)
            if not data:
                raise ConnectionError("conexão fechada")
            buf += data.decode("utf-8", errors="ignore")
            *linhas, buf = buf.split("\r\n")
            for ln in linhas:
                if ln.startswith("PING"):
                    s.sendall(b"PONG :tmi.twitch.tv\r\n")
                elif " PRIVMSG " in ln:
                    user = ln[1:ln.find("!")]
                    texto = ln.split(" :", 1)[1] if " :" in ln else ""
                    with self.lock:
                        self.msgs.append((time.time(), user, texto))

    def janela(self, seg):
        agora = time.time()
        with self.lock:
            while self.msgs and self.msgs[0][0] < agora - 600:
                self.msgs.popleft()
            return [m for m in self.msgs if m[0] >= agora - seg]


class ChatYouTube(Chat):
    """Chat de live do YouTube: o yt-dlp grava o chat ao vivo num .json (uma linha por lote, a cada ~5s)."""

    def __init__(self, canal, url):
        super().__init__(canal)
        self.url = url

    def run(self):
        pasta = os.path.join(BASE, "work", f"ytchat_{self.canal}")
        os.makedirs(pasta, exist_ok=True)
        while True:
            for p in glob.glob(os.path.join(pasta, "chat*")):
                try:
                    os.remove(p)
                except OSError:
                    pass
            log.info("chat: lendo chat do YouTube em %s", self.url)
            proc = subprocess.Popen(
                ["yt-dlp", "--no-warnings", "--quiet", "--skip-download", "--write-subs",
                 "--sub-langs", "live_chat", "-o", os.path.join(pasta, "chat"), self.url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            arq, pos = None, 0
            while proc.poll() is None:
                time.sleep(2)
                if arq is None:
                    achados = glob.glob(os.path.join(pasta, "chat.live_chat.json.part"))
                    if not achados:
                        continue
                    arq = achados[0]
                try:
                    with open(arq, encoding="utf-8", errors="ignore") as f:
                        f.seek(pos)
                        bloco = f.read()
                        fim = bloco.rfind("\n")
                        if fim < 0:
                            continue
                        pos += len(bloco[:fim + 1].encode("utf-8"))
                    self._ler(bloco[:fim + 1])
                except OSError:
                    pass
            log.warning("chat do YouTube caiu (live acabou?). Tentando de novo em 30s.")
            time.sleep(30)

    def _ler(self, texto):
        # o chat do YouTube chega ~40s atrasado em lotes: usa a hora de chegada (como na Twitch) e
        # compensa com "antes" maior no canais.json; só descarta o histórico antigo do começo
        limite = time.time() - 120
        for ln in texto.splitlines():
            try:
                acoes = json.loads(ln)["replayChatItemAction"]["actions"]
            except (ValueError, KeyError):
                continue
            for a in acoes:
                r = a.get("addChatItemAction", {}).get("item", {}).get("liveChatTextMessageRenderer")
                if not r:
                    continue
                t = int(r.get("timestampUsec", 0)) / 1e6 or time.time()
                if t < limite:
                    continue  # histórico antigo que vem no começo
                partes = []
                for run in r.get("message", {}).get("runs", []):
                    if "text" in run:
                        partes.append(run["text"])
                    elif "emoji" in run:
                        partes.append((run["emoji"].get("shortcuts") or [""])[0])
                user = r.get("authorName", {}).get("simpleText", "?")
                with self.lock:
                    self.msgs.append((time.time(), user, " ".join(partes)))


class ChatKick(Chat):
    """Chat da Kick pelo websocket público (Pusher) que o próprio site usa, sem conta.
    Via não oficial: se a Kick mudar algo, cai aqui e só reconecta."""

    # chave pública do Pusher que o site da Kick usa (não é segredo); só serve de reserva
    CHAVE_PADRAO = {"app_key": "34bf7a0ff419a2a775b9", "cluster": "us2"}
    CABECALHO = {"User-Agent": "Mozilla/5.0", "Accept": "application/json", "Content-Type": "application/json"}
    EMOTE = re.compile(r"\[emote:\d+:([^\]]+)\]")  # [emote:123:KEKW] -> KEKW

    def _json(self, url, corpo=None):
        import urllib.request
        req = urllib.request.Request(url, data=corpo, headers=self.CABECALHO)
        return json.load(urllib.request.urlopen(req, timeout=20))

    def _loop(self):
        import websocket  # pacote websocket-client
        sala = self._json(f"https://kick.com/api/v2/channels/{self.canal}")["chatroom"]["id"]
        try:  # a Kick informa a chave atual do Pusher neste endpoint
            corpo = json.dumps({"client": {"id": "clipador", "type": "web"},
                                "capabilities": {"accepted_providers": [{"provider": "pusher"}]}}).encode()
            cred = self._json("https://web.kick.com/api/v1/realtime/connection", corpo)["data"]["connections"][0]["credentials"]
            cred["app_key"], cred["cluster"]
        except Exception as e:  # noqa: BLE001
            log.warning("chat kick: sem config do realtime (%s), usando chave padrão", e)
            cred = self.CHAVE_PADRAO
        ws = websocket.create_connection(
            f"wss://ws-{cred['cluster']}.pusher.com/app/{cred['app_key']}?protocol=7&client=js&version=8.4.0&flash=false",
            timeout=150)
        try:
            ws.recv()
            ws.send(json.dumps({"event": "pusher:subscribe", "data": {"auth": "", "channel": f"chatrooms.{sala}.v2"}}))
            log.info("chat: conectado na Kick %s (sala %s)", self.canal, sala)
            while True:
                m = json.loads(ws.recv())
                ev = m.get("event", "")
                if ev == "pusher:ping":
                    ws.send(json.dumps({"event": "pusher:pong", "data": {}}))
                elif ev.endswith("ChatMessageEvent"):
                    d = json.loads(m["data"])
                    texto = self.EMOTE.sub(r"\1", d.get("content", ""))
                    with self.lock:
                        self.msgs.append((time.time(), d.get("sender", {}).get("username", "?"), texto))
        finally:
            ws.close()


# ---------------------------------------------------------------- detector
_CAT = {"t": 0, "v": (None, None)}


def o_que_passa(canal, cfg):
    """(categoria, título) da live agora, de graça pela própria plataforma. Cache de 5 min. Falhou -> (None, None).
    Na Twitch precisa do twitch.env (veja twitch.env.exemplo); sem ele, devolve (None, None)."""
    if time.time() - _CAT["t"] < 300:
        return _CAT["v"]
    import urllib.request
    plat, url = cfg.get("plataforma", "twitch"), cfg.get("url", "")
    slug = url.rstrip("/").split("/")[-1] if url else canal
    cat = tit = None
    try:
        if plat == "kick":
            req = urllib.request.Request(f"https://kick.com/api/v2/channels/{slug}", headers=ChatKick.CABECALHO)
            ls = (json.load(urllib.request.urlopen(req, timeout=20)) or {}).get("livestream") or {}
            cat = ", ".join(c.get("name", "") for c in ls.get("categories") or []) or None
            tit = ls.get("session_title")
        elif plat == "youtube":
            r = subprocess.run(["yt-dlp", "--skip-download", "--print", "%(title)s", url],
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
            tit = r.stdout.strip() or None
        else:
            import vod
            d = vod.twitch()("streams", user_login=slug).get("data") or []
            if d:
                cat, tit = d[0].get("game_name"), d[0].get("title")
    except Exception as e:  # noqa: BLE001
        log.warning("não consegui ver a categoria da live: %s", str(e)[:150])
    _CAT.update(t=time.time(), v=(cat, tit))
    return cat, tit


def pontuar(msgs):
    """Mensagens nos últimos 10s, com peso extra pra reação (kkkk, KEKW...)."""
    usuarios = set()
    repetidas = collections.Counter()
    score = 0.0
    for _, u, txt in msgs:
        if u in usuarios:  # mesmo usuário spammando conta menos
            score += 0.3
            continue
        usuarios.add(u)
        chave = txt.strip().lower()
        repetidas[chave] += 1
        hype = HYPE.search(txt)
        if repetidas[chave] > 3 and not hype:  # corrente/comando do chat ("EUTO") conta pouco
            score += 0.3
            continue
        score += 2.5 if hype else 1.0
    return score


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("canal")
    ap.add_argument("--qualidade", default="1080p60,720p60,best")
    ap.add_argument("--antes", type=int, default=100, help="segundos antes do pico (contexto do que levou a ele)")
    ap.add_argument("--depois", type=int, default=90, help="segundos depois do pico (curto demais corta a história antes do fim)")
    ap.add_argument("--ratio", type=float, default=2.5, help="quantas vezes acima do normal pra cortar")
    ap.add_argument("--minimo", type=float, default=20, help="score mínimo absoluto")
    ap.add_argument("--cooldown", type=int, default=90)
    ap.add_argument("--so-categoria", default="",
                    help="regex: marca no .json se a categoria/título da live bate (ex.: \"minecraft|valorant\")")
    args = ap.parse_args()
    filtro = re.compile(args.so_categoria, re.IGNORECASE) if args.so_categoria else None

    canal = args.canal.lower()
    setup_logging(canal)
    buf_dir = os.path.join(BASE, "buffer", canal)
    os.makedirs(buf_dir, exist_ok=True)
    for p in glob.glob(os.path.join(buf_dir, "*.ts")):
        os.remove(p)
    with open(os.path.join(BASE, f"clipador_{canal}.pid"), "w") as f:
        f.write(str(os.getpid()))

    cfg = {}
    try:
        cfg = json.load(open(os.path.join(BASE, "canais.json"), encoding="utf-8")).get(canal, {})
    except (OSError, ValueError):
        pass
    args.antes = cfg.get("antes", args.antes)
    args.depois = cfg.get("depois", args.depois)
    grav = Gravador(canal, buf_dir, args.qualidade)
    if cfg.get("plataforma") == "youtube":
        grav.url = cfg["url"]
        chat = ChatYouTube(canal, cfg["url"])
    elif cfg.get("plataforma") == "kick":
        grav.url = cfg.get("url") or f"https://kick.com/{canal}"
        chat = ChatKick(canal)
    else:
        chat = Chat(canal)
    grav.start()
    chat.start()

    hoje = dt.date.today().isoformat()
    csv_path = os.path.join(BASE, "logs", f"chat_{canal}_{hoje}.csv")
    novo = not os.path.exists(csv_path)
    csv = open(csv_path, "a", encoding="utf-8", buffering=1)
    if novo:
        csv.write("hora,score,base,limiar,msgs\n")

    historico = collections.deque(maxlen=300)  # 5 min de amostras
    inicio = time.time()
    ultimo_corte = 0.0
    pendentes = []  # (t_pico, score, mensagens)
    ultimo_csv = ultimo_limpa = 0.0

    log.info("rodando. Cortes em %s", os.path.join(BASE, "clips"))
    while True:
        time.sleep(1)
        agora = time.time()
        msgs = chat.janela(10)
        score = pontuar(msgs)
        base = statistics.median(historico) if historico else 0.0
        limiar = max(base * args.ratio, args.minimo)
        historico.append(score)

        if agora - ultimo_csv >= 5:
            hora = dt.datetime.now().strftime("%H:%M:%S")
            csv.write(f"{hora},{score:.1f},{base:.1f},{limiar:.1f},{len(msgs)}\n")
            ultimo_csv = agora

        aquecido = agora - inicio > 120
        if aquecido and score >= limiar and agora - ultimo_corte > args.cooldown:
            ultimo_corte = agora
            log.info("PICO: score %.0f (normal %.0f) — corte agendado", score, base)
            pendentes.append((agora, score, list(msgs)))

        # pico pode continuar subindo: atualiza o melhor momento dentro do cooldown
        for i, (t, sc, m) in enumerate(pendentes):
            if agora - t < 10 and score > sc:
                pendentes[i] = (t, score, list(msgs))

        prontos = [p for p in pendentes if agora >= p[0] + args.depois + SEG_LEN + 3]
        for p in prontos:
            pendentes.remove(p)
            t, sc, m = p
            dia = dt.datetime.fromtimestamp(t)
            pasta = os.path.join(BASE, "clips", dia.date().isoformat())
            os.makedirs(pasta, exist_ok=True)
            nome = f"{dia:%H%M%S}_{canal}_score{int(sc)}"
            destino = os.path.join(pasta, nome + ".mp4")
            # áudio dos ~2 min anteriores, só pra IA entender o contexto
            cortar(buf_dir, t - args.antes - 120, t - args.antes,
                   os.path.join(pasta, nome + "_antes.m4a"), so_audio=True)
            if cortar(buf_dir, t - args.antes, t + args.depois, destino):
                cont = collections.Counter(txt.strip() for _, _, txt in m)
                cat, tit = o_que_passa(canal, cfg)
                # com --so-categoria: True/False se a live bate; None = sem filtro ou não deu pra saber
                bate = None
                if filtro and (cat or tit):
                    bate = bool(filtro.search(f"{cat or ''} {tit or ''}"))
                with open(os.path.join(pasta, nome + ".json"), "w", encoding="utf-8") as f:
                    json.dump({
                        "categoria": cat, "titulo_live": tit, "categoria_bate": bate,
                        "canal": canal, "antes": args.antes - cfg.get("atraso_chat", 0), "hora_pico": f"{dia:%H:%M:%S}", "score": round(sc, 1),
                        "normal": round(base, 1), "msgs_no_pico": len(m),
                        "mais_repetidas": cont.most_common(10),
                        "amostra": [txt for _, _, txt in m[:40]],
                    }, f, ensure_ascii=False, indent=2)
                log.info("CORTE salvo: %s", destino)

        if agora - ultimo_limpa > 30:
            limpar_buffer(buf_dir, manter_seg=max(360, args.antes + args.depois + 150))  # guarda ~6 min no disco
            ultimo_limpa = agora


if __name__ == "__main__":
    main()
