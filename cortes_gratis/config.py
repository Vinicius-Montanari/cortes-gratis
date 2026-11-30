"""Caminhos e configuração do Cortes Grátis.

Tudo que o programa baixa (ffmpeg, modelos de transcrição, a IA local e os
vídeos) fica dentro da pasta do programa. Então, se você colocar o programa
em F:\\cortes-gratis, nada vai parar no seu C:.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from copy import deepcopy
from pathlib import Path

# Pasta raiz do programa. Rodando pelo código: onde está o README.
# Rodando pelo .exe instalado: a pasta do Cortes Gratis.exe.
if getattr(sys, "frozen", False):
    RAIZ = Path(sys.executable).resolve().parent
else:
    RAIZ = Path(__file__).resolve().parent.parent

# Dá pra mudar a pasta de dados com a variável CORTES_DADOS, se quiser
# deixar o programa num disco e os arquivos pesados em outro.
DADOS = Path(os.environ.get("CORTES_DADOS", RAIZ / "dados")).resolve()

PASTA_FERRAMENTAS = DADOS / "ferramentas"    # ffmpeg
PASTA_WHISPER = DADOS / "modelos-whisper"    # modelos de transcrição
PASTA_OLLAMA = DADOS / "ollama"              # programa da IA local
PASTA_OLLAMA_MODELOS = DADOS / "ollama" / "modelos"
PASTA_PROJETOS = DADOS / "projetos"          # um subpasta por vídeo cortado
PASTA_MARCA = DADOS / "marca"                # seu logo
ARQUIVO_CONFIG = DADOS / "config.json"

# Bibliotecas que guardam cache na pasta do usuário (no C:) passam a guardar aqui.
os.environ.setdefault("HF_HOME", str(DADOS / "cache-huggingface"))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
# O modelo do Whisper vem do Hugging Face e não precisa de conta. Sem isto, o
# console mostra "unauthenticated requests... set a HF_TOKEN", que assusta mas
# não é erro.
os.environ.setdefault("HF_HUB_VERBOSITY", "error")
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("XDG_CACHE_HOME", str(DADOS / "cache"))

PADRAO: dict = {
    # Ordem em que as IAs são tentadas. Quando uma falha ou acaba a cota
    # grátis, passa pra próxima. A local fica por último, como reserva.
    "ordem_ia": ["groq", "gemini", "ollama"],
    "ia": {
        "groq": {
            "ativo": True,
            "chave": "",
            "modelo": "llama-3.3-70b-versatile",
            "url": "https://api.groq.com/openai/v1",
        },
        "gemini": {
            "ativo": True,
            "chave": "",
            "modelo": "",  # vazio = escolhe sozinho o "flash" mais novo
            "url": "https://generativelanguage.googleapis.com/v1beta/openai",
        },
        "ollama": {
            "ativo": True,
            "chave": "",
            "modelo": "qwen2.5:7b",
            # Porta própria (11435) pra não misturar com um Ollama do sistema.
            "url": "http://127.0.0.1:11435/v1",
        },
    },
    # Conferência pela imagem: depois que a IA de texto aprova um trecho,
    # uma IA que enxerga olha 4 quadros e reprova menu, loja, loading etc.
    "visao": {
        "ativo": True,
        "ordem": ["gemini", "ollama"],     # Gemini se tiver chave; senão a local
        "modelo_local": "qwen3-vl:4b-instruct",
        "peso": 0.4,                       # quanto a nota da imagem pesa na nota final
    },
    "whisper": {
        "modelo": "auto",   # auto = large-v3-turbo com placa de vídeo, small sem
        "dispositivo": "auto",  # auto, cuda ou cpu
    },
    "corte": {
        "nota_minima": 6,       # clipes com nota menor são descartados
        "ajuste_local": 1,      # a IA local é mais boazinha: exige 1 ponto a mais dela
        "max_clipes": 8,        # por hora de vídeo (contada no relógio da live)
        "candidatos": 24,       # quantos trechos a IA avalia, por hora de vídeo
        "dur_min": 20,
        "dur_max": 60,
        "layout": "desfocado",  # desfocado, quadrado, centro ou camera
        "mostrar_legenda": True,   # legenda palavra por palavra no vídeo (o .srt sai sempre)
        "legenda_maiuscula": True,
        "mostrar_gancho": True,
        "mostrar_credito": True,
    },
    # Layout "camera": câmera do streamer em cima, jogo embaixo. Os retângulos
    # são frações do vídeo original [x, y, largura, altura]. Cada canal tem o
    # seu (a câmera fica num lugar diferente em cada live); "ultimo" é o que
    # foi salvo por último e serve de ponto de partida pra canal novo.
    "camera": {
        "padrao": {
            "cam": [0.0, 0.0, 0.25, 0.25],   # canto de cima à esquerda
            "jogo": [0.0, 0.0, 1.0, 1.0],    # a tela toda (pega o centro)
            "topo": 0.15,                    # espaço vazio acima da câmera
            "cam_largura": 1.0,              # largura da câmera na tela 9:16
            "espaco": 0.0,                   # espaço entre a câmera e o jogo
        },
        "canais": {},
        "ultimo": "",
    },
    # Sua marca: logo e @ de quem fez o corte. Posições em fração da tela
    # (0 a 1, centro do elemento), então valem pra qualquer layout.
    "marca": {
        "ativo": False,
        "logo": "",             # nome do arquivo em dados/marca
        "logo_x": 0.86, "logo_y": 0.215,
        "logo_tam": 0.14,       # largura do logo em fração da largura do vídeo
        "texto": "",            # ex.: "corte: @seunome"
        "texto_x": 0.5, "texto_y": 0.215,
        "texto_tam": 44,        # tamanho da letra (vídeo de 1080 de largura)
        "opacidade": 0.9,
        "quando": "sempre",     # sempre ou inicio_fim (só 4 s no começo e no fim)
        "zona": "tiktok",       # só pro editor: qual app mostrar por cima
    },
}

_trava = threading.Lock()


def _mesclar(base: dict, novo: dict) -> dict:
    saida = deepcopy(base)
    for k, v in (novo or {}).items():
        if isinstance(v, dict) and isinstance(saida.get(k), dict):
            saida[k] = _mesclar(saida[k], v)
        else:
            saida[k] = v
    return saida


def carregar() -> dict:
    with _trava:
        if ARQUIVO_CONFIG.exists():
            try:
                salvo = json.loads(ARQUIVO_CONFIG.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                salvo = {}
            return _mesclar(PADRAO, salvo)
        return deepcopy(PADRAO)


def salvar(cfg: dict) -> dict:
    cfg = _mesclar(PADRAO, cfg)
    with _trava:
        DADOS.mkdir(parents=True, exist_ok=True)
        tmp = ARQUIVO_CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(ARQUIVO_CONFIG)
    return cfg


def chave_canal(fonte: dict) -> str:
    """Nome usado pra guardar a posição da câmera de cada canal."""
    return str(fonte.get("canal_id") or fonte.get("canal") or "").strip().lower()


def camera_de(cfg: dict, canal: str) -> dict:
    """Posição da câmera do canal; canal novo parte da última salva."""
    cam = cfg.get("camera") or PADRAO["camera"]
    salvo = cam["canais"].get(canal) or cam["canais"].get(cam.get("ultimo") or "") or {}
    return _mesclar(cam["padrao"], salvo)


def preparar_pastas() -> None:
    for p in (DADOS, PASTA_FERRAMENTAS, PASTA_WHISPER, PASTA_PROJETOS):
        p.mkdir(parents=True, exist_ok=True)
