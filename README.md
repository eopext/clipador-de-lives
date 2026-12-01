# clipador-de-lives

Grava uma live (Twitch, YouTube ou Kick), fica de olho no chat e salva um corte sozinho toda vez que o chat explode.
Roda no seu PC, sem conta, sem API paga e sem IA.

*English below.*

## Como funciona

1. O `streamlink` grava a live em pedaços de 6 segundos e guarda só os últimos ~6 minutos no disco.
2. Ao mesmo tempo, o programa lê o chat (na Twitch, o IRC anônimo, sem login).
3. A cada segundo ele dá uma nota pros últimos 10 segundos de chat:
   - cada pessoa diferente conta 1 ponto;
   - reação ("kkkk", KEKW, "clipa", "meu deus", "wtf"...) conta 2,5;
   - a mesma pessoa mandando várias vezes, ou uma corrente copiada por todo mundo, conta só 0,3.
4. Quando a nota passa de **2,5 vezes o normal dos últimos 5 minutos** (e de um mínimo de 20), marca um pico.
5. Espera a história terminar e salva o corte: **100 s antes + 90 s depois** do pico.
   Junto vão um `.json` com as mensagens que mais se repetiram no pico e o `_antes.m4a`,
   com o áudio dos 2 minutos anteriores, pra quem for editar entender o contexto.

Esses números saíram de semanas rodando em lives brasileiras grandes. Dá pra mudar tudo pela linha de comando.

## Instalar

Precisa de Python 3.10+ e do [ffmpeg](https://ffmpeg.org/download.html) no PATH.

```
pip install -r requirements.txt
```

## Usar

```
python clipador.py nome_do_canal
```

Os cortes vão pra `clips/AAAA-MM-DD/`. Os primeiros 2 minutos servem só pra aprender o ritmo normal do chat, então nenhum corte sai nesse começo.

| Opção | Padrão | O que faz |
|---|---|---|
| `--antes` | 100 | segundos antes do pico |
| `--depois` | 90 | segundos depois do pico |
| `--ratio` | 2,5 | quantas vezes acima do normal pra cortar |
| `--minimo` | 20 | nota mínima, pra não cortar chat parado |
| `--cooldown` | 90 | segundos entre um corte e outro |
| `--qualidade` | `1080p60,720p60,best` | qualidade pedida ao streamlink |
| `--so-categoria` | — | regex; marca no `.json` se a categoria da live bate (ex.: `"minecraft\|valorant"`) |

### YouTube e Kick

Crie um `canais.json` (modelo em `canais.exemplo.json`) com a plataforma e o link:

```json
{
  "canal_do_youtube": {"plataforma": "youtube", "url": "https://www.youtube.com/@canal/live", "antes": 140, "atraso_chat": 40},
  "canal_da_kick":    {"plataforma": "kick", "url": "https://kick.com/canal"}
}
```

O chat do YouTube chega uns 40 s atrasado, por isso o `antes` maior.
A Kick é lida pelo mesmo websocket público que o site usa. Não é oficial e pode quebrar se a Kick mudar algo.

### Recuperar uma live que já passou (só Twitch)

```
python vod.py nome_do_canal 18:15 21:00 --top 12
```

Usa os clipes que o próprio público criou na Twitch como sinal de momento bom e baixa do VOD os mais vistos, no mesmo formato.
Precisa de um app grátis da Twitch (<https://dev.twitch.tv/console>). Copie `twitch.env.exemplo` para `twitch.env` e preencha.

### Calibrar

Cada canal gera `logs/chat_<canal>_<data>.csv` com a nota, o normal e o limiar a cada 5 s.
Se estiver cortando demais, suba `--ratio` ou `--minimo`. Se estiver cortando de menos, desça.

## Aviso

O vídeo das lives é dos streamers. Respeite os termos de cada plataforma e o direito de quem faz a live antes de publicar qualquer corte.

## Licença

MIT

---

## English

Records a live stream (Twitch, YouTube or Kick), watches the chat and saves a clip on its own every time chat explodes.
Runs locally, with no account, no paid API and no AI.

**How:** `streamlink` keeps a rolling ~6 min buffer in 6 s segments. Every second, the last 10 s of chat get a score:
1 per unique user, 2.5 for reactions (lol spam, KEKW, "clip it", Portuguese "kkkk"...), and 0.3 for repeat senders and copy-paste chains.
When the score goes above **2.5× the median of the last 5 min** (and above 20), it saves **100 s before + 90 s after** the peak.
It also saves a `.json` with the top chat lines and an audio file of the 2 minutes before the clip.

```
pip install -r requirements.txt   # plus ffmpeg on PATH
python clipador.py channel_name
python vod.py channel_name 18:15 21:00   # Twitch only: rebuild clips from a past VOD using viewer-made clips
```

The code and comments are in Brazilian Portuguese, and the reaction list is tuned for Brazilian chat.
It works on any chat, but you may want to add your language's reactions to the `HYPE` regex in `clipador.py`.
