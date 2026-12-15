# -*- coding: utf-8 -*-
"""
Guardião Protheus v3 — monitor da fila do Movidesk
==================================================
Acompanha em tempo (quase) real os tickets NOVOS, públicos e SEM responsável que dizem
respeito ao Protheus (infra, ponto eletrônico, RH...), avisa no Discord e no painel local
(http://127.0.0.1:5000) e mostra o placar de produtividade do analista.

Uso:
    python monitor.py                    inicia o monitor
    python monitor.py --open-browser     inicia e abre o painel no navegador
    python monitor.py --config           (re)configura token, webhook e analista
    python monitor.py --diagnostico      grava diagnostico_filtro.csv (o que o filtro aceitou/descartou)

Ajustes do dia a dia (palavras-chave, intervalos, nível de detalhe no Discord...) ficam no
config.json — veja o README.md.
"""
from __future__ import annotations

import argparse
import collections
import copy
import csv
import getpass
import html
import json
import logging
import logging.handlers
import os
import re
import secrets
import socket
import sys
import threading
import time
import unicodedata
import webbrowser
from datetime import datetime, timedelta, timezone

try:
    import requests
except ImportError:  # main() mostra a orientação de instalação
    requests = None

VERSAO = "3.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FUSO_BRASIL = timezone(timedelta(hours=-3))  # o Brasil não tem horário de verão desde 2019

ARQUIVO_CONFIG = os.path.join(BASE_DIR, "config.json")
ARQUIVO_HISTORICO = os.path.join(BASE_DIR, "historico_alertas.json")
ARQUIVO_DIAGNOSTICO = os.path.join(BASE_DIR, "diagnostico_filtro.csv")
ARQUIVO_PAINEL = os.path.join(BASE_DIR, "painel.html")
PASTA_LOGS = os.path.join(BASE_DIR, "logs")

SERVICO_KEYRING = "GuardiaoProtheus"
VAR_TOKEN = "MOVIDESK_TOKEN"
VAR_WEBHOOK = "DISCORD_WEBHOOK_URL"
VAR_ANALISTA = "MOVIDESK_ANALISTA"
NOMES_CREDENCIAIS = (VAR_TOKEN, VAR_WEBHOOK, VAR_ANALISTA)

log = logging.getLogger("guardiao")


# =====================================================================================
# 1) CONFIGURAÇÃO
# =====================================================================================
PALETA = ["#ef5350", "#ffa726", "#fdd835", "#42a5f5", "#26a69a", "#ab47bc", "#8d6e63", "#78909c"]

# Palavras que indicam que o ticket é do produto. Basta UMA delas aparecer no texto.
TERMOS_EXCLUSAO_PRODUTO_PADRAO = [
    "totvs rm", "rm totvs", "linha rm", "rm labore", "rm chronus", "rm vitae",
    "datasul", "ems", "logix", "fluig", "winthor", "consinco", "sap", "senior"
]

TERMOS_PRODUTO_PADRAO = [
    "protheus", "proteus", "totvs", "advpl", "tlpp", "dbaccess", "smartclient", "sigapon", "sigagpe",
]

# Termos técnicos agrupados por assunto. O ticket precisa citar o produto E ao menos um termo.
# A ordem dos grupos é a prioridade (o primeiro define a cor do alerta).
GRUPOS_PADRAO = [
    {"nome": "Queda / Rede / Banco", "cor": "#ef5350", "termos": [
        "fora do ar", "indisponível", "indisponibilidade", "sistema parado", "ambiente parado",
        "protheus caiu", "sistema caiu", "derrubado", "inoperante", "não abre", "tela branca",
        "travando", "travou", "parou de funcionar", "sem acesso", "erro de conexão",
        "falha de conexão", "timeout", "time out",
        "terminal server", "acesso remoto", "rdp", "vpn", "firewall", "infraestrutura", "tcloud",
        "servidor", "servidores", "banco de dados", "sql server", "oracle", "postgres",
        "deadlock", "lock", "disco cheio", "cpu 100", "lentidão"]},
    {"nome": "Erro AdvPL / Log", "cor": "#ffa726", "termos": [
        "error log", "errorlog", "log de erro", "access violation", "variable does not exist",
        "type mismatch", "invalid read", "invalid write", "unhandled exception", "out of memory",
        "fatal error", "call stack", "thread error", "interrupted", "crash"]},
    {"nome": "Infra / Serviços", "cor": "#fdd835", "termos": [
        "appserver", "totvsappserver", "dbaccess", "totvsdbaccess", "license server", "sem licença",
        "smartclient", "webagent", "webapp", "broker", "serviço rest", "api rest", "webservice",
        "web service", "habilitação", "liberação de acesso", "liberação de porta",
        "configuração de ambiente", "instância", "certificado digital", "ssl", "tls",
        "serviço do protheus", "serviço parado", "subir serviço", "reiniciar serviço", "schedule",
        "smartclient html"]},
    {"nome": "Atualização / Patch / RPO", "cor": "#42a5f5", "termos": [
        "patch", "pacote de atualização", "expedição contínua", "atualização de release",
        "migração de release", "atualização do protheus", "atualização protheus", "atualização taf",
        "atualização tss", "rpo", "apo", "tttp120", "upddistr", "dicionário de dados",
        "compatibilizador", "binário", "build"]},
    {"nome": "Ponto Eletrônico", "cor": "#26a69a", "termos": [
        "ponto eletrônico", "sigapon", "marcação de ponto", "batida de ponto", "espelho de ponto",
        "banco de horas", "relógio de ponto", "relógio rep", "arquivo afd", "afd", "abono de ponto",
        "fechamento de ponto", "integração de ponto", "meu rh"]},
    {"nome": "RH / eSocial", "cor": "#ab47bc", "termos": [
        "sigagpe", "gestão de pessoal", "recursos humanos", "admissão", "demissão", "afastamento",
        "férias", "rescisão", "folha de pagamento", "esocial", "e-social", "s-2200", "s-2230",
        "s-2299", "s-1200", "s-1210", "cadastro de funcionário", "benefícios", "vale transporte",
        "vale refeição"]},
]

NIVEIS_BACKLOG_PADRAO = [
    {"nivel": "N1", "padroes": ["n1", "nivel 1", "nível 1", "suporte n1", "atendimento n1"]},
    {"nivel": "N2", "padroes": ["n2", "nivel 2", "nível 2", "suporte n2", "atendimento n2"]},
    {"nivel": "N3", "padroes": ["n3", "nivel 3", "nível 3", "suporte n3", "atendimento n3", "protheus rh n3", "equipe protheus"]},
]

CONFIG_PADRAO = {
    "url_base_movidesk": "https://amstbc.movidesk.com",
    "api_url": "https://api.movidesk.com/public/v1",
    "autenticacao": "url",
    "host_painel": "127.0.0.1",
    "porta": 5000,
    "pin_painel": "",
    "intervalo_fila_segundos": 180,
    "filtro_fila": "status eq 'Novo'",
    "incluir_n1_na_fila": True,
    "tamanho_fila": 100,
    "pausa_paginas_fila_segundos": 6,
    "corte_desde_horas": 720,
    "corte_campo_data": "createdDate",
    "intervalo_metricas_segundos": 300,
    "intervalo_backlog_segundos": 600,
    "max_paginas_metricas": 5,
    "pausa_entre_paginas_segundos": 15,
    "filtro_extra_metricas": "",
    "max_alertas_por_ciclo": 5,
    "discord_resumos": False,
    "discord_detalhe": "completo",
    "discord_mensagem_inicio": False,
    "sla_amarelo_minutos": 15,
    "sla_vermelho_minutos": 30,
    "diagnostico": False,
    "termos_exclusao_produto": list(TERMOS_EXCLUSAO_PRODUTO_PADRAO),
    "termos_produto": TERMOS_PRODUTO_PADRAO,
    "grupos": GRUPOS_PADRAO,
    "niveis_backlog": NIVEIS_BACKLOG_PADRAO,
}

_LIMITES_INT = {
    "porta": (1024, 65535),
    "intervalo_fila_segundos": (20, 3600),
    "tamanho_fila": (1, 500),
    "pausa_paginas_fila_segundos": (0, 60),
    "corte_desde_horas": (0, 2160),
    "intervalo_metricas_segundos": (60, 7200),
    "intervalo_backlog_segundos": (60, 7200),
    "max_paginas_metricas": (1, 50),
    "pausa_entre_paginas_segundos": (6, 60),   # abaixo de 6 s o placar estoura o limite de 10 req/min
    "max_alertas_por_ciclo": (1, 25),
    "sla_amarelo_minutos": (1, 10000),
    "sla_vermelho_minutos": (1, 10000),
}


class ConfigInvalida(Exception):
    """Problema no config.json; a mensagem já é amigável para exibir ao usuário."""


def _ler_texto_arquivo(caminho):
    with open(caminho, "rb") as f:
        bruto = f.read()
    for codificacao in ("utf-8-sig", "cp1252"):  # cp1252: Bloco de Notas antigo ("ANSI")
        try:
            return bruto.decode(codificacao)
        except UnicodeDecodeError:
            continue
    return bruto.decode("utf-8", errors="replace")


def _lista_de_textos(cfg, chave):
    valor = cfg.get(chave)
    if (not isinstance(valor, list) or not valor
            or not all(isinstance(t, str) and t.strip() for t in valor)):
        raise ConfigInvalida(f"'{chave}' deve ser uma lista com ao menos um texto não vazio.")
    return [t.strip() for t in valor]


def validar_config(cfg):
    """Confere tipos e limites; devolve o dict normalizado ou levanta ConfigInvalida."""
    for chave, (minimo, maximo) in _LIMITES_INT.items():
        v = cfg.get(chave)
        if isinstance(v, bool) or not isinstance(v, int) or not (minimo <= v <= maximo):
            raise ConfigInvalida(
                f"'{chave}' deve ser um número inteiro entre {minimo} e {maximo} (valor atual: {v!r}).")
    if cfg["sla_amarelo_minutos"] >= cfg["sla_vermelho_minutos"]:
        raise ConfigInvalida("'sla_amarelo_minutos' deve ser menor que 'sla_vermelho_minutos'.")

    for chave in ("url_base_movidesk", "api_url"):
        v = cfg.get(chave)
        if not isinstance(v, str) or not re.match(r"^https?://\S+$", v.strip()):
            raise ConfigInvalida(f"'{chave}' deve ser um endereço começando com http:// ou https://.")
        cfg[chave] = v.strip().rstrip("/")
    for chave, validos in (("autenticacao", ("url", "cabecalho")), ("discord_detalhe", ("completo", "reduzido")), ("corte_campo_data", ("createdDate", "lastUpdate"))):
        if cfg.get(chave) not in validos:
            raise ConfigInvalida(f"'{chave}' deve ser um destes valores: {', '.join(validos)}.")
    for chave in ("filtro_fila",):
        if not isinstance(cfg.get(chave), str) or not cfg[chave].strip():
            raise ConfigInvalida(f"'{chave}' deve ser um texto não vazio.")
    if not isinstance(cfg.get("filtro_extra_metricas"), str):
        raise ConfigInvalida("'filtro_extra_metricas' deve ser um texto (pode ficar vazio).")
    for chave in ("discord_mensagem_inicio", "diagnostico"):
        if not isinstance(cfg.get(chave), bool):
            raise ConfigInvalida(f"'{chave}' deve ser true ou false.")

    cfg["termos_produto"] = _lista_de_textos(cfg, "termos_produto")
    grupos = cfg.get("grupos")
    if not isinstance(grupos, list) or not grupos:
        raise ConfigInvalida("'grupos' deve ser uma lista com ao menos um grupo.")
    validados = []
    for i, g in enumerate(grupos):
        if not isinstance(g, dict):
            raise ConfigInvalida(f"Grupo nº {i + 1} de 'grupos' deve ter a forma {{\"nome\": ..., \"termos\": [...]}}.")
        nome = g.get("nome")
        if not isinstance(nome, str) or not nome.strip():
            raise ConfigInvalida(f"Grupo nº {i + 1} de 'grupos' precisa de um 'nome'.")
        cor = g.get("cor") or PALETA[i % len(PALETA)]
        if not isinstance(cor, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", cor):
            raise ConfigInvalida(f"A 'cor' do grupo '{nome}' deve ser no formato #RRGGBB (ex.: #ef5350).")
        termos = _lista_de_textos(g, "termos")
        validados.append({"nome": nome.strip(), "cor": cor.lower(), "termos": termos})
    cfg["grupos"] = validados
    niveis_cfg = cfg.get("niveis_backlog")
    if not isinstance(niveis_cfg, list) or not niveis_cfg:
        raise ConfigInvalida("'niveis_backlog' deve ser uma lista com ao menos um nível.")
    niveis_validados = []
    for i, item_nv in enumerate(niveis_cfg):
        if not isinstance(item_nv, dict) or not isinstance(item_nv.get("nivel"), str) or not item_nv["nivel"].strip():
            raise ConfigInvalida(f"Item nº {i + 1} de 'niveis_backlog' precisa de um 'nivel' não vazio.")
        padroes = item_nv.get("padroes")
        if not isinstance(padroes, list) or not all(isinstance(p, str) and p.strip() for p in padroes):
            raise ConfigInvalida(f"O nível '{item_nv['nivel']}' precisa de uma lista 'padroes' com textos não vazios.")
        niveis_validados.append({"nivel": item_nv["nivel"].strip(), "padroes": [p.strip() for p in padroes]})
    cfg["niveis_backlog"] = niveis_validados
    return cfg


def carregar_config(caminho=None):
    """Lê o config.json (se existir) por cima dos padrões e valida."""
    cfg = copy.deepcopy(CONFIG_PADRAO)
    caminho = caminho or ARQUIVO_CONFIG
    if os.path.exists(caminho):
        try:
            dados = json.loads(_ler_texto_arquivo(caminho))
        except json.JSONDecodeError as e:
            raise ConfigInvalida(
                f"O arquivo de configuração tem um erro de formato (linha {e.lineno}, coluna {e.colno}): "
                f"{e.msg}. Dica: confira vírgulas e aspas.") from None
        except OSError as e:
            raise ConfigInvalida(f"Não consegui ler o arquivo de configuração: {e.strerror}.") from None
        if not isinstance(dados, dict):
            raise ConfigInvalida("O config.json deve conter um objeto { ... } no nível principal.")
        for chave, valor in dados.items():
            if chave.startswith("_"):  # "_ajuda", "_comentario"...
                continue
            if chave not in CONFIG_PADRAO:
                print(f"[AVISO] Chave desconhecida no config.json (ignorada): {chave}")
                continue
            cfg[chave] = valor
    return validar_config(cfg)


# =====================================================================================
# 2) TEXTO, DATAS E CLASSIFICAÇÃO
# =====================================================================================
# Só tags de verdade (<b>, </p>, <br/>, <!-- -->). Um "<" solto no texto ("se a < b ...") NÃO apaga o
# trecho até o próximo ">" — o que faria sumir frases inteiras (ex.: "Protheus fora do ar").
_RX_TAG = re.compile(r"<!--.*?-->|</?[A-Za-z][^<>]*>", re.DOTALL)


def normalizar_texto(texto):
    """Minúsculas, sem acento, sem HTML e sem pontuação (só letras, números e espaços)."""
    if not texto:
        return ""
    sem_html = html.unescape(_RX_TAG.sub(" ", str(texto)))
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFD", sem_html) if unicodedata.category(c) != "Mn")
    so_alfanumerico = re.sub(r"[^a-zA-Z0-9\s]", " ", sem_acento)
    return re.sub(r"\s+", " ", so_alfanumerico).lower().strip()


def limpar_html(texto):
    if not texto:
        return ""
    return re.sub(r"\s+", " ", html.unescape(_RX_TAG.sub(" ", str(texto)))).strip()


def _texto(valor, padrao=""):
    """Qualquer valor do Movidesk -> str segura. Troca caracteres inválidos (ex.: emoji cortado ao
    meio, "surrogate" solto) por '?', que quebrariam o CSV, o JSON do painel ou o Discord."""
    if valor is None:
        return padrao
    s = valor if isinstance(valor, str) else str(valor)
    s = s.encode("utf-8", "replace").decode("utf-8")
    return s if s.strip() else padrao


_RX_ISO = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(Z|z|[+-]\d{2}:?\d{2})?$")


def converter_iso_para_utc(valor):
    """'2026-12-10T18:00:00.1234567' (UTC, como o Movidesk devolve) -> datetime com fuso UTC."""
    if not valor:
        return None
    m = _RX_ISO.match(str(valor).strip())
    if not m:
        return None
    try:
        dt = datetime.strptime(f"{m.group(1)}T{m.group(2)}", "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    fuso = m.group(3)
    if fuso and fuso not in ("Z", "z"):
        sinal = 1 if fuso[0] == "+" else -1
        dt = dt - sinal * timedelta(hours=int(fuso[1:3]), minutes=int(fuso[-2:]))
    return dt.replace(tzinfo=timezone.utc)


def converter_iso_para_brasilia(valor):
    dt = converter_iso_para_utc(valor)
    return dt.astimezone(FUSO_BRASIL) if dt else None


def formatar_data_brasil(valor):
    dt = converter_iso_para_brasilia(valor)
    if not dt:
        return str(valor) if valor else "Não informada"
    return dt.strftime("%d/%m/%Y às %H:%M")


def agora_br():
    return datetime.now(FUSO_BRASIL)


def nivel_urgencia(urgencia):
    if not urgencia:
        return "nd"
    u = normalizar_texto(urgencia)
    if any(x in u for x in ("alta", "urgent", "critic")):
        return "alta"
    if any(x in u for x in ("media", "normal")):
        return "media"
    if "baixa" in u:
        return "baixa"
    return "nd"


def formatar_urgencia(urgencia):
    if not urgencia:
        return "⚪ Não definida"
    emoji = {"alta": "🔴", "media": "🟡", "baixa": "🟢"}.get(nivel_urgencia(urgencia), "⚪")
    return f"{emoji} {urgencia}"


def compilar_termos(termos):
    """Regex de PALAVRAS INTEIRAS para os termos (já normalizados).

    Evita o erro clássico da busca por pedaço de palavra ('apo' em 'após', 'rpo' em
    'corporativo', 'lock' em 'block'). O plural (s/es) só é aceito quando a última palavra do
    termo tem 5+ letras ('patch' -> 'patches'); siglas curtas casam apenas sozinhas. Números
    colados ao termo são aceitos ('protheus12', 'appserver01'), pois são nomes comuns de ambiente.
    """
    normalizados = []
    for termo in termos:
        n = normalizar_texto(termo)
        if n and n not in normalizados:
            normalizados.append(n)
    if not normalizados:
        return None
    partes = []
    for n in sorted(normalizados, key=len, reverse=True):
        ultima = n.split()[-1]
        sufixo = ""
        if ultima.isalpha():
            sufixo = (r"(?:s|es)?" if len(ultima) >= 5 else "") + r"\d*"
        partes.append(re.escape(n) + sufixo)
    return re.compile(r"\b(?:" + "|".join(partes) + r")\b")


class Classificacao:
    __slots__ = ("relevante", "motivo", "grupos", "termos")

    def __init__(self, relevante, motivo, grupos, termos):
        self.relevante = relevante
        self.motivo = motivo
        self.grupos = grupos
        self.termos = termos


MOTIVOS_DESCARTE = {
    "sem_produto": "Não cita o produto (Protheus/TOTVS...)",
    "sem_termo_tecnico": "Nenhum termo técnico do escopo",
}


_TERMOS_ANALISE_REGRA_MODULO = (
    "analisar regra", "analise de regra", "regra de negocio", "regra de negócio",
    "como funciona", "funcionamento do modulo", "funcionamento do módulo",
    "duvida funcional", "dúvida funcional", "avaliacao do processo", "avaliação do processo",
    "qual a forma de", "como realizar", "duvida de sistema", "dúvida de sistema",
    "comportamento da rotina", "regra da rotina", "duvida de negocio", "dúvida de negócio"
)

_TERMOS_CONFIGURADOR_PSDU = (
    "configurador", "sigacfg", "psdu", "apsdu", "dicionario", "dicionário",
    "upddistr", "tttp120", "sx2", "sx3", "sx6", "six", "sxb", "rpo", "compilacao", "compilação"
)

_GRUPOS_PERMITIDOS_COM_MODULO = {
    "erro advpl / log",
    "atualizacao / patch / rpo",
    "atualização / patch / rpo",
    "queda / rede / banco",
    "infra / servicos",
    "infra / serviços",
    "ponto eletronico",
    "ponto eletrônico",
    "rh / esocial",
    "entrada / documento",
}

_TERMOS_MODULOS_OUTROS = (
    "faturamento", "faturar", "nota fiscal", "nf e", "nfe", "nfs e",
    "nfse", "fiscal", "compras", "pedido de compra", "cotacao", "fornecedor",
    "estoque", "sigaest", "estoque custos", "empenho", "empenhados", "faturamento avulso",
    "faturamento individual", "saldo em estoque", "financeiro", "sigafin", "contas a pagar", "contas a receber",
    "titulo", "titulos", "boleto", "bordero", "cheque", "cbnef",
    "contabil", "contabilidade", "sigactb", "lancamento contabil", "consorcio", "dre",
    "sped", "ecd", "ecf", "oficina", "veiculo", "veiculos",
    "frota", "tms", "sigatms", "gestao de frotas", "gestão de frotas", "transporte",
    "logistica", "logística", "wms", "sigawms", "oms", "sigaoms",
    "frete", "cte", "mdfe", "manifesto de carga", "conhecimento de transporte", "manutencao de veiculos",
    "manutenção de veículos", "ordem de servico de oficina", "ordem de serviço de oficina", "pecas", "peças", "pcp",
    "sigapcp", "producao", "produção", "ordem de producao", "ordem de produção", "mrp",
    "engenharia de produto", "sigapms", "projetos", "gestao de projetos", "gestão de projetos", "contratos",
    "gestao de contratos", "gestão de contratos", "sigacnt", "licitacao", "licitação", "qualidade",
    "sigaqie", "sigaqmt", "inspecao", "inspeção", "nao conformidade", "não conformidade",
    "ativo fixo", "atf", "sigaatf", "patrimonio", "patrimônio", "depreciacao",
    "depreciação", "comercio exterior", "comércio exterior", "eic", "eec", "easy import",
    "easy export", "importacao", "importação", "exportacao", "exportação", "drawback",
    "juridico", "jurídico", "sigajuri", "processo judicial", "varejo", "loja",
    "sigaloja", "pdv", "front loja", "frontloja", "crm", "call center",
    "atendimento", "telemarketing", "field service", "sigafte", "agro", "pfs"
)

_GRUPOS_SEMPRE_PERMITIDOS_MODULOS_OUTROS = {
    "erro advpl / log",
    "atualizacao / patch / rpo",
    "atualização / patch / rpo",
    "ponto eletronico",
    "ponto eletrônico",
    "rh / esocial",
    "entrada / documento",
}


class Classificador:
    """Decide se um ticket interessa e por quê (grupos + termos que dispararam)."""

    def __init__(self, termos_produto, grupos, termos_exclusao=None):
        self.rx_exclusao = compilar_termos(termos_exclusao or [])
        self.rx_produto = compilar_termos(termos_produto)
        self.grupos = [(g["nome"], g["cor"], compilar_termos(g["termos"]), g.get("alertar_discord", True)) for g in grupos]

    def classificar(self, texto_normalizado):
        if self.rx_exclusao and self.rx_exclusao.search(texto_normalizado):
            return Classificacao(False, "outro_produto", [], [])
        if not self.rx_produto or not self.rx_produto.search(texto_normalizado):
            return Classificacao(False, "sem_produto", [], [])
        grupos, termos = [], []
        tem_gatilho_discord = False
        for nome, cor, rx, alertar_dc in self.grupos:
            if rx is None:
                continue
            achados = sorted({m.group(0) for m in rx.finditer(texto_normalizado)})
            if achados:
                grupos.append({"nome": nome, "cor": cor})
                termos.extend(t for t in achados if t not in termos)
                if alertar_dc:
                    tem_gatilho_discord = True
        if not grupos:
            return Classificacao(False, "sem_termo_tecnico", [], [])

        texto_norm_limpo = normalizar_texto(texto_normalizado)
        citou_modulo_outro = any(
            re.search(r"\b" + re.escape(normalizar_texto(m)) + r"\b", texto_norm_limpo)
            for m in _TERMOS_MODULOS_OUTROS
        )
        parece_analise_regra = any(
            re.search(r"\b" + re.escape(normalizar_texto(p)) + r"\b", texto_norm_limpo)
            for p in _TERMOS_ANALISE_REGRA_MODULO
        )

        # Grupos que representam a área de atuação do usuário (RH/Ponto/MDT/eSocial/Entrada)
        # ou infraestrutura/atualização/erro técnico do Protheus
        tem_infra_erro_ou_atualizacao = any(
            normalizar_texto(g["nome"]) in {
                "erro advpl / log",
                "atualizacao / patch / rpo",
                "atualização / patch / rpo",
                "queda / rede / banco",
                "infra / servicos",
                "infra / serviços",
            }
            for g in grupos
        )
        tem_area_rh_ponto_entrada = any(
            normalizar_texto(g["nome"]) in {
                "rh / esocial",
                "ponto eletronico",
                "ponto eletrônico",
                "entrada / documento",
            }
            for g in grupos
        )

        tem_configurador_ou_psdu = any(
            re.search(r"\b" + re.escape(normalizar_texto(c)) + r"\b", texto_norm_limpo)
            for c in _TERMOS_CONFIGURADOR_PSDU
        )

        # Se for pedido de regra de negócio/funcionamento sem erro técnico, travamento/lentidão/queda,
        # atualização, configurador/PSDU ou RH/ponto, não notifica no Discord.
        if parece_analise_regra and not (tem_infra_erro_ou_atualizacao or tem_configurador_ou_psdu or tem_area_rh_ponto_entrada):
            return Classificacao(False, "analise_regra_modulo", grupos, termos)

        # Se citou outro módulo, só notifica no Discord se houver tema de infraestrutura/erro/atualização,
        # configurador/PSDU ou da área de RH/Ponto/MDT/eSocial/Entrada.
        if citou_modulo_outro and not (tem_infra_erro_ou_atualizacao or tem_area_rh_ponto_entrada or tem_configurador_ou_psdu):
            return Classificacao(False, "modulo_fora_escopo_sem_foco", grupos, termos)

        if not tem_gatilho_discord:
            return Classificacao(False, "apenas_painel", grupos, termos)
        return Classificacao(True, "ok", grupos, termos)


# =====================================================================================
# 3) LOG SEGURO (nunca imprime token/webhook)
# =====================================================================================
_SEGREDOS = set()
_RX_TOKEN = re.compile(r"(token=)[^&\s'\")]+", re.IGNORECASE)
_RX_WEBHOOK = re.compile(r"(/api/(?:v\d+/)?webhooks/\d+/)[A-Za-z0-9._\-]+")
_RX_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/=]+", re.IGNORECASE)


def registrar_segredo(valor):
    """Guarda um valor sensível para ser mascarado em qualquer mensagem de log."""
    valor = (valor or "").strip()
    if len(valor) < 6:
        return
    _SEGREDOS.add(valor)
    if "/webhooks/" in valor:  # o "segredo" do webhook é o último pedaço da URL
        _SEGREDOS.add(valor.rstrip("/").rsplit("/", 1)[-1])


def redigir(texto):
    """Troca segredos conhecidos (e padrões ?token=..., /webhooks/id/segredo) por ***."""
    s = str(texto)
    for segredo in sorted(_SEGREDOS, key=len, reverse=True):
        s = s.replace(segredo, "***")
    s = _RX_TOKEN.sub(r"\1***", s)
    s = _RX_WEBHOOK.sub(r"\1***", s)
    return _RX_BEARER.sub(r"\1***", s)


class FormatadorSeguro(logging.Formatter):
    def format(self, record):
        return redigir(super().format(record))


def configurar_logging(verboso=False):
    """Console + arquivo logs/guardiao.log (rotativo), sempre com segredos mascarados."""
    fmt = FormatadorSeguro("%(asctime)s [%(levelname)s] %(message)s", "%d/%m %H:%M:%S")
    raiz = logging.getLogger()
    for h in list(raiz.handlers):
        raiz.removeHandler(h)
    raiz.setLevel(logging.WARNING)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    raiz.addHandler(console)
    try:
        os.makedirs(PASTA_LOGS, exist_ok=True)
        arquivo = logging.handlers.RotatingFileHandler(
            os.path.join(PASTA_LOGS, "guardiao.log"), maxBytes=512 * 1024, backupCount=3, encoding="utf-8")
        arquivo.setFormatter(fmt)
        raiz.addHandler(arquivo)
    except OSError as e:
        print(f"[AVISO] Não foi possível gravar logs/guardiao.log: {e.strerror}")
    log.setLevel(logging.DEBUG if verboso else logging.INFO)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # sem 1 linha por consulta do painel


def descrever_erro(exc):
    """Descrição curta e SEGURA de uma exceção do requests (a mensagem original traz URL e token)."""
    ex = requests.exceptions
    if isinstance(exc, ex.SSLError):
        return "falha de certificado SSL — a rede da empresa inspeciona HTTPS?"
    if isinstance(exc, ex.ProxyError):
        return "falha no proxy"
    if isinstance(exc, ex.Timeout):
        return "tempo esgotado"
    if isinstance(exc, ex.ConnectionError):
        return "sem conexão com o servidor"
    return type(exc).__name__


def resumo_corpo(resp, limite=200):
    try:
        return redigir(" ".join(resp.text.split()))[:limite]
    except Exception:
        return ""


def segundos_retry_after(resp, padrao=60.0):
    """Quanto esperar após um 429: cabeçalho Retry-After (s) ou 'retry_after' no corpo."""
    try:
        valor = resp.headers.get("Retry-After")
        if valor:
            return max(1.0, min(float(valor), 900.0))
    except (ValueError, TypeError, AttributeError):
        pass
    try:
        corpo = resp.json()
        if isinstance(corpo, dict) and "retry_after" in corpo:
            v = float(corpo["retry_after"])
            if v > 100:  # versões antigas da API do Discord usavam milissegundos
                v /= 1000.0
            return max(0.5, min(v, 900.0))
    except Exception:
        pass
    return padrao


# =====================================================================================
# 4) DISCORD
# =====================================================================================
class ResultadoEnvio:
    """ok: enviado. permanente: não adianta repetir o MESMO pedido (webhook inválido, 400...)."""
    __slots__ = ("ok", "permanente", "status", "detalhe")

    def __init__(self, ok, permanente=False, status=None, detalhe=""):
        self.ok = ok
        self.permanente = permanente
        self.status = status
        self.detalhe = detalhe


def enviar_discord(webhook_url, payload, tentativas=3, dormir=time.sleep, timeout=10):
    """Envia ao Discord CONFERINDO a resposta (o v2 tratava qualquer resposta como sucesso)."""
    ultimo = ResultadoEnvio(False, False, None, "não enviado")
    for n in range(1, tentativas + 1):
        try:
            r = requests.post(webhook_url, json=payload, timeout=timeout)
        except requests.exceptions.RequestException as e:
            ultimo = ResultadoEnvio(False, False, None, descrever_erro(e))
            if n < tentativas:
                dormir(2 * n)
            continue
        st = r.status_code
        if 200 <= st < 300:
            return ResultadoEnvio(True, False, st, "")
        if st == 429:
            ultimo = ResultadoEnvio(False, False, st, "limite de envios do Discord")
            if n < tentativas:
                dormir(min(segundos_retry_after(r, 2.0), 15.0))
            continue
        if st >= 500 or st == 403:  # 403 pode ser bloqueio momentâneo (ex.: Cloudflare): não é "webhook inválido"
            texto = (f"erro no servidor do Discord (HTTP {st})" if st >= 500
                     else "acesso negado pelo Discord (HTTP 403)")
            ultimo = ResultadoEnvio(False, False, st, texto)
            if n < tentativas:
                dormir(2 * n)
            continue
        if st in (401, 404):
            return ResultadoEnvio(False, True, st, f"webhook inválido ou removido (HTTP {st})")
        return ResultadoEnvio(False, True, st, f"o Discord recusou a mensagem (HTTP {st}): {resumo_corpo(r)}")
    return ultimo


def validar_webhook(webhook_url, timeout=10):
    """Confere o webhook SEM postar mensagem (GET na própria URL do webhook)."""
    try:
        r = requests.get(webhook_url, timeout=timeout)
    except requests.exceptions.RequestException as e:
        return ResultadoEnvio(False, False, None, descrever_erro(e))
    if r.status_code == 200:
        return ResultadoEnvio(True, False, 200, "")
    if r.status_code in (401, 404):
        return ResultadoEnvio(False, True, r.status_code, f"webhook inválido ou removido (HTTP {r.status_code})")
    return ResultadoEnvio(False, False, r.status_code, f"não foi possível validar (HTTP {r.status_code})")


def cortar(texto, limite):
    texto = "" if texto is None else str(texto)
    return texto if len(texto) <= limite else texto[: max(limite - 1, 0)].rstrip() + "…"


def escapar_markdown(texto):
    """Faz o texto do cliente aparecer literalmente no Discord: sem negrito/itálico/código e, principalmente,
    sem virar link disfarçado ("[Redefinir senha](http://golpe)") nem "menção" (<@&123>) ou link <url>."""
    return re.sub(r"([\\*_`~|\[\]()<])", r"\\\1", str(texto or ""))


def _campo(nome, valor, inline=True, escapar=True):
    v = cortar(valor, 300).strip() or "—"  # o Discord recusa campo vazio
    return {"name": cortar(nome, 256), "value": escapar_markdown(v) if escapar else v, "inline": inline}


def _cor_para_int(hex_cor, padrao=15158332):
    try:
        return int(hex_cor.lstrip("#"), 16)
    except (AttributeError, ValueError):
        return padrao


def montar_payload_alerta(t, detalhe="completo"):
    """Mensagem do alerta. 'reduzido' omite cliente, solicitante e trecho do relato (LGPD)."""
    grupos = t.get("grupos") or []
    gatilho = ", ".join(g["nome"] for g in grupos) or "—"
    if t.get("termos"):
        gatilho += " • " + ", ".join(t["termos"][:6])
    completo = detalhe != "reduzido"

    campos = []
    if completo:
        campos.append(_campo("🏢 Cliente", t.get("cliente")))
    campos.append(_campo("⚡ Urgência", t.get("urgencia_fmt"), escapar=False))
    campos.append(_campo("🕒 Aberto em", t.get("data_abertura"), escapar=False))
    if completo:
        campos.append(_campo("👤 Solicitante", t.get("solicitante")))
    campos.append(_campo("📂 Categoria", t.get("categoria")))
    campos.append(_campo("🛠️ Serviço", t.get("servico"), False))
    campos.append(_campo("🔎 Gatilho", gatilho, False))
    campos.append(_campo("🔗 Link", f"[Abrir Ticket #{t['id']}]({t['link']})", False, escapar=False))

    embed = {
        "title": cortar(f"🎫 Ticket #{t['id']} — {t.get('assunto')}", 250),
        "url": t["link"],
        "color": _cor_para_int(grupos[0]["cor"]) if grupos else 15158332,
        "fields": campos,
    }
    if completo:
        desc = cortar(t.get("descricao"), 250)
        embed["description"] = (f"**Relato do cliente:** _{escapar_markdown(desc)}_" if desc
                                else "_Sem descrição._")
    return {
        "username": "Guardião Protheus",
        "content": "🚨 **ALERTA — novo ticket do Protheus na fila!**",
        "embeds": [embed],
        "allowed_mentions": {"parse": []},
    }


LIMITE_RESUMO = 3800  # caracteres da descrição de uma mensagem-resumo (o Discord aceita 4096)


def _linha_resumo(t):
    return f"• [#{t['id']}]({t['link']}) — {escapar_markdown(cortar(t.get('assunto'), 80))}"


def dividir_resumos(tickets, limite=LIMITE_RESUMO):
    """Quebra a lista em lotes que cabem numa mensagem-resumo cada (nenhum ticket fica de fora)."""
    lotes, atual, tamanho = [], [], 0
    for t in tickets:
        custo = len(_linha_resumo(t)) + 1
        if atual and tamanho + custo > limite:
            lotes.append(atual)
            atual, tamanho = [], 0
        atual.append(t)
        tamanho += custo
    if atual:
        lotes.append(atual)
    return lotes


def montar_payload_resumo(tickets):
    """Uma mensagem para vários tickets (evita rajada de alertas). Use dividir_resumos() antes."""
    return {
        "username": "Guardião Protheus",
        "content": "🚨 **Vários tickets novos do Protheus na fila**",
        "embeds": [{
            "title": cortar(f"📋 +{len(tickets)} tickets novos (resumo)", 250),
            "description": cortar("\n".join(_linha_resumo(t) for t in tickets) + "\n\n_Apenas tickets novos e ativos da sua área disparam alerta no Discord._", 4000),
            "color": 15158332,
        }],
        "allowed_mentions": {"parse": []},
    }


# =====================================================================================
# 5) TICKETS, HISTÓRICO, DIAGNÓSTICO E ESTADO COMPARTILHADO
# =====================================================================================
def extrair_ticket(bruto, url_base):
    """JSON do Movidesk -> dict simples. None se não for ticket público e sem responsável."""
    if not isinstance(bruto, dict) or bruto.get("type") != 2:
        return None
    _owner_val = bruto.get("owner")
    _equipe_val = normalizar_texto(_texto(bruto.get("ownerTeam")))
    _eh_n2_ou_n3 = bool(re.search(r"\b(?:n2|nivel 2|suporte n2|atendimento n2|n3|nivel 3|suporte n3|atendimento n3)\b", _equipe_val))
    if _owner_val is not None and _eh_n2_ou_n3:
        return None
        return None
    try:
        tid = int(bruto.get("id"))
    except (TypeError, ValueError):
        return None
    # Tudo passa por _texto(): um campo com tipo ou conteúdo inesperado vira texto seguro em vez de
    # derrubar o ciclo inteiro (e silenciar a fila por causa de UM ticket esquisito).
    assunto = _texto(bruto.get("subject"), "Sem assunto")
    categoria = _texto(bruto.get("category"), "Sem categoria")
    niveis = (_texto(bruto.get(k)) for k in ("serviceFirstLevel", "serviceSecondLevel", "serviceThirdLevel"))
    servico = " > ".join(n for n in niveis if n) or "Não informado"
    clientes = bruto.get("clients")
    primeiro = clientes[0] if isinstance(clientes, list) and clientes and isinstance(clientes[0], dict) else {}
    cliente = _texto(primeiro.get("businessName"), "Sem cliente")
    criador = bruto.get("createdBy")
    solicitante = _texto(criador.get("businessName") if isinstance(criador, dict) else None, "Não identificado")
    acoes = bruto.get("actions")
    descricao = ""
    if isinstance(acoes, list) and acoes and isinstance(acoes[0], dict):
        descricao = limpar_html(_texto(acoes[0].get("description")))
    criado = converter_iso_para_utc(bruto.get("createdDate"))
    urgencia = _texto(bruto.get("urgency"))
    return {
        "id": tid,
        "assunto": assunto,
        "categoria": categoria,
        "servico": servico,
        "cliente": cliente,
        "solicitante": solicitante,
        "descricao": descricao,
        "status": _texto(bruto.get("status"), "Não informado"),
        "urgencia": urgencia,
        "urgencia_nivel": nivel_urgencia(urgencia),
        "urgencia_fmt": formatar_urgencia(urgencia),
        "data_abertura": formatar_data_brasil(bruto.get("createdDate")),
        "criado_ts": criado.timestamp() if criado else None,
        "atualizado_ts": converter_iso_para_utc(bruto.get("lastUpdate")).timestamp() if converter_iso_para_utc(bruto.get("lastUpdate")) else None,
        "link": f"{url_base}/Ticket/Edit/{tid}",
    }


def _eh_inteiro(valor):
    return isinstance(valor, int) and not isinstance(valor, bool)


class Historico:
    """Tickets que já foram alertados. Evita repetir alerta mesmo após reiniciar o monitor.

    primeira_carga=True quando não há histórico (arquivo ausente, vazio ou o '[]' do formato antigo,
    ex.: arquivo de exemplo no pacote): o 1º ciclo só REGISTRA os tickets que já estão na fila, sem
    alertar (evita a rajada). Já um arquivo que EXISTE mas não pôde ser lido nunca é tratado assim:
    perder alertas em silêncio é pior do que repetir alguns (o envio é limitado por ciclo) — nesse caso
    `aviso` explica o que houve e aparece no painel.
    """
    LIMITE = 500

    def __init__(self, caminho):
        self.caminho = caminho
        self.ids = set()
        self.primeira_carga = True
        self.aviso = ""
        self.sujo = False  # há ids ainda não gravados em disco (a gravação é tentada de novo a cada ciclo)
        self._carregar()

    def _ilegivel(self, motivo):
        log.warning("Histórico de alertas ilegível (%s): os tickets que já estão na fila podem ser avisados "
                    "de novo.", motivo)
        self.primeira_carga = False
        self.aviso = ("O histórico de alertas estava ilegível e foi recriado: tickets que já estavam na fila "
                      "podem ser avisados de novo.")

    def _carregar(self):
        if not os.path.exists(self.caminho):
            return
        try:
            with open(self.caminho, "r", encoding="utf-8-sig") as f:  # -sig: aceita BOM do Bloco de Notas
                conteudo = f.read()
        except (OSError, UnicodeError) as e:
            return self._ilegivel(type(e).__name__)
        if not conteudo.strip():  # arquivo vazio = marcador de exemplo, igual a "não existe"
            return
        try:
            dados = json.loads(conteudo)
        except ValueError as e:
            return self._ilegivel(type(e).__name__)
        if isinstance(dados, dict) and isinstance(dados.get("ids"), list):  # formato v3
            self.ids = {i for i in dados["ids"] if _eh_inteiro(i)}
            self.primeira_carga = False
        elif isinstance(dados, list):  # formato antigo (v2): lista simples de IDs
            self.ids = {i for i in dados if _eh_inteiro(i)}
            self.primeira_carga = not self.ids
        else:
            self._ilegivel("formato desconhecido")

    def adicionar(self, tid):
        self.ids.add(int(tid))
        self.sujo = True

    def salvar(self):
        """Grava de forma atômica (arquivo temporário + troca) para não corromper em queda."""
        dados = {
            "versao": 3,
            "atualizado_em": agora_br().isoformat(timespec="seconds"),
            "ids": sorted(self.ids)[-self.LIMITE:],
        }
        temporario = self.caminho + ".tmp"
        try:
            with open(temporario, "w", encoding="utf-8") as f:
                json.dump(dados, f)
            os.replace(temporario, self.caminho)
            self.sujo = False
            return True
        except OSError as e:
            log.warning("Não consegui gravar o histórico (%s); tento de novo no próximo ciclo.", e.strerror)
            return False


class Diagnostico:
    """Registra em CSV o que o filtro aceitou/descartou (uma linha por ticket), para ajustar o filtro."""
    CAMPOS = ["data_hora", "id", "resultado", "motivo", "grupos", "termos", "assunto"]

    def __init__(self, caminho):
        self.caminho = caminho
        self._vistos = set()

    def registrar(self, item, c):
        chave = (item["id"], c.relevante)
        if chave in self._vistos:
            return
        try:
            novo = not os.path.exists(self.caminho)
            # errors="replace": um caractere inválido no assunto não pode derrubar o ciclo
            with open(self.caminho, "a", newline="", encoding="utf-8-sig", errors="replace") as f:
                w = csv.writer(f, delimiter=";")
                if novo:
                    w.writerow(self.CAMPOS)
                w.writerow([_csv_seguro(x) for x in (
                    agora_br().strftime("%d/%m/%Y %H:%M:%S"), item["id"],
                    "ACEITO" if c.relevante else "descartado",
                    "" if c.relevante else MOTIVOS_DESCARTE.get(c.motivo, c.motivo),
                    " | ".join(g["nome"] for g in c.grupos), " | ".join(c.termos), item["assunto"])])
            self._vistos.add(chave)  # só depois de gravar: se o Excel estava com o arquivo aberto, tenta de novo
        except Exception as e:  # nunca deixa o diagnóstico atrapalhar os alertas
            log.warning("Não consegui gravar o diagnóstico (%s); tento de novo no próximo ciclo.",
                        getattr(e, "strerror", None) or type(e).__name__)


def _csv_seguro(valor):
    """Evita 'injeção de fórmula': quem abre ticket controla o assunto, e o Excel executaria =HYPERLINK(...)."""
    s = str(valor)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


class Estado:
    """Dados compartilhados entre as threads e o painel (acesso protegido por lock)."""
    CAMPOS_FILA = ("id", "status", "assunto", "categoria", "servico", "cliente", "solicitante", "urgencia",
                   "urgencia_nivel", "data_abertura", "criado_ts", "atualizado_ts", "grupos", "termos", "link")
    CAMPOS_DESCARTADO = ("id", "assunto", "cliente", "urgencia", "urgencia_nivel", "data_abertura", "motivo", "link")

    def __init__(self, cfg):
        self._lock = threading.Lock()
        self._cfg = cfg
        self._status = "Iniciando..."
        self._status_ok = False
        self._fila = []
        self._descartados = []
        self._rotina = []
        self._alertas = collections.deque(maxlen=20)
        self._seq = 0
        self._boot_id = secrets.token_hex(4)  # muda a cada início do monitor: o painel aberto percebe o reinício
        self._avisos = {}
        self._metricas = {"analista": "", "hoje": 0, "semana": 0, "mes": 0, "atualizado_em": None,
                          "incompleto": False, "aviso": "", "erro": "", "ids": []}
        self._backlog_niveis = {"atualizado_em": None, "erro": "", "niveis": []}

    def definir_status(self, texto, ok):
        with self._lock:
            self._status, self._status_ok = texto, bool(ok)

    def definir_fila(self, fila, descartados, rotina=()):
        with self._lock:
            self._fila, self._descartados, self._rotina = list(fila), list(descartados), list(rotina)

    def registrar_alerta(self, item):
        """Cada ticket novo vira um alerta com número de sequência (o painel toca o bipe 1x por alerta)."""
        with self._lock:
            self._seq += 1
            self._alertas.append({
                "seq": self._seq, "id": item["id"], "cliente": item.get("cliente", ""),
                "assunto": item.get("assunto", ""), "grupos": [g["nome"] for g in item.get("grupos", [])],
            })

    def definir_aviso(self, chave, texto):
        with self._lock:
            if texto:
                self._avisos[chave] = texto
            else:
                self._avisos.pop(chave, None)

    def atualizar_backlog_niveis(self, dados):
        with self._lock:
            self._backlog_niveis = dict(dados)

    def atualizar_metricas(self, **campos):
        with self._lock:
            self._metricas.update(campos)

    def snapshot(self, agora=None):
        agora = time.time() if agora is None else agora

        def publico(t, campos):
            d = {k: t.get(k) for k in campos}
            ts = t.get("criado_ts")
            d["idade_min"] = max(0, int((agora - ts) // 60)) if ts else None
            return d

        with self._lock:
            return {
                "versao": VERSAO,
                "boot_id": self._boot_id,
                "status": self._status,
                "status_ok": self._status_ok,
                "avisos": [texto for _, texto in sorted(self._avisos.items())],
                "fila": [publico(t, self.CAMPOS_FILA) for t in self._fila],
                "rotina": [publico(t, self.CAMPOS_FILA) for t in self._rotina],
                "descartados": [publico(t, self.CAMPOS_DESCARTADO) for t in self._descartados],
                "alertas": list(self._alertas),
                "metricas": dict(self._metricas),
                "backlog_niveis": dict(self._backlog_niveis),
                "sla": {"amarelo_min": self._cfg["sla_amarelo_minutos"],
                        "vermelho_min": self._cfg["sla_vermelho_minutos"]},
            }


# =====================================================================================
# 6) CLIENTE DO MOVIDESK, MONITOR DA FILA E PLACAR
# =====================================================================================
class ClienteMovidesk:
    def __init__(self, cfg, token, sessao=None):
        self.api = cfg["api_url"]
        self.modo = cfg["autenticacao"]
        self.token = token
        self.sessao = sessao or requests.Session()

    def get_tickets(self, params, timeout=20):
        params = dict(params)
        cabecalhos = {}
        if self.modo == "cabecalho":
            cabecalhos["Authorization"] = f"Bearer {self.token}"
        else:
            params["token"] = self.token
        return self.sessao.get(f"{self.api}/tickets", params=params, headers=cabecalhos, timeout=timeout)


SELECT_FILA = ("id,type,subject,category,urgency,serviceFirstLevel,serviceSecondLevel,"
               "serviceThirdLevel,createdDate,status")
_EXPAND_BASE = "clients($select=businessName),createdBy($select=businessName),owner($select=businessName)"
# Do mais completo ao mais simples: se a API recusar (HTTP 400), o monitor desce um degrau sozinho.
EXPANDS_FILA = [
    _EXPAND_BASE + ",actions($select=description;$top=1)",
    _EXPAND_BASE + ",actions($select=description)",
    _EXPAND_BASE,
]


class MonitorFila:
    """Consulta a fila, classifica os tickets, avisa o Discord e atualiza o painel."""

    REVALIDAR_WEBHOOK_S = 600        # com o webhook marcado como inválido, confere de novo a cada 10 min
    RETORNAR_AO_COMPLETO_S = 1800    # depois de simplificar a consulta, tenta o formato completo a cada 30 min

    def __init__(self, cfg, cliente, webhook, estado, classificador, historico,
                 diagnostico=None, dormir=time.sleep, webhook_invalido=False, relogio=time.monotonic):
        self.cfg = cfg
        self.cliente = cliente
        self.webhook = webhook
        self.estado = estado
        self.classificador = classificador
        self.historico = historico
        self.diagnostico = diagnostico
        self.dormir = dormir
        self.relogio = relogio
        self.variante = 0
        self.proxima_subida = None
        self.falhas_consecutivas = 0
        self.baseline_pendente = historico.primeira_carga
        self.anunciados = set()      # tickets que já geraram alerta no painel nesta sessão
        self.desistidos = set()      # ticket que o Discord recusou (HTTP 400): sem retentativa nesta sessão
        self.webhook_invalido = webhook_invalido
        self.proxima_revalidacao = relogio() + self.REVALIDAR_WEBHOOK_S if webhook_invalido else 0.0
        self.discord_falhas = 0      # falhas seguidas (transitórias) ao falar com o Discord
        self.discord_espera_ate = 0.0
        self._ultima_falha = None
        self._ignorados = set()      # tickets com formato inesperado já registrados no log
        if historico.aviso:
            estado.definir_aviso("historico", historico.aviso)

    # ---- consulta ---------------------------------------------------------------------
    def _filtro_efetivo(self):
        f = (self.cfg.get("filtro_fila") or "").strip()
        exclusao_encerrados = (
            "status ne 'Fechado' and status ne 'Resolvido' and status ne 'Cancelado' "
            "and status ne 'Encerrado' and baseStatus ne 'Closed' and baseStatus ne 'Resolved'"
        )
        if not f or f.lower() == "status eq 'novo'" or f.lower() == 'status eq "novo"':
            base_filtro = exclusao_encerrados
        else:
            base_filtro = f"({f}) and ({exclusao_encerrados})"

        horas = int(self.cfg.get("corte_desde_horas") or 0)
        if horas > 0:
            campo_data = self.cfg.get("corte_campo_data") or "createdDate"
            if campo_data not in ("createdDate", "lastUpdate"):
                campo_data = "createdDate"
            dt_corte_utc = datetime.now(timezone.utc) - timedelta(hours=horas)
            iso_corte = dt_corte_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            return f"({base_filtro}) and {campo_data} ge {iso_corte}"
        return base_filtro

    def _params(self):
        return {
            "$select": SELECT_FILA,
            "$expand": EXPANDS_FILA[self.variante],
            "$filter": self._filtro_efetivo(),
            "$orderby": "id desc",
            "$top": self.cfg["tamanho_fila"],
        }

    def _tentar_formato_completo(self):
        """Depois de simplificar a consulta (a API recusou o $expand), volta a tentar o formato completo
        de tempos em tempos: o problema pode ter sido passageiro."""
        if self.variante > 0 and self.proxima_subida is not None and self.relogio() >= self.proxima_subida:
            log.info("Tentando de novo o formato completo da consulta (com o relato do cliente).")
            self.variante = 0
            self.proxima_subida = None

    def _coletar_fila_paginada(self, base):
        """Busca até tamanho_fila (ex.: 500) em lotes de até 100 por requisição da API Movidesk."""
        alvo_total = int(self.cfg.get("tamanho_fila", 500))
        pausa = float(self.cfg.get("pausa_paginas_fila_segundos", 6))
        tam_lote = 100
        acumulado = []
        skip = 0

        while len(acumulado) < alvo_total:
            pedido = min(tam_lote, alvo_total - len(acumulado))
            params = self._params()
            params["$top"] = pedido
            params["$skip"] = skip
            resp = self.cliente.get_tickets(params, timeout=20)
            st = resp.status_code
            if st == 200:
                try:
                    lote = resp.json()
                except ValueError:
                    return None, self._falha("Resposta inesperada do Movidesk (não é uma lista de tickets).", base)
                if not isinstance(lote, list):
                    return None, self._falha("Resposta inesperada do Movidesk (não é uma lista de tickets).", base)
                acumulado.extend(lote)
                if len(lote) < pedido:
                    break
                skip += len(lote)
                if len(acumulado) < alvo_total and pausa > 0:
                    self.dormir(pausa)
            elif st in (401, 403):
                return None, self._falha(
                    f"O Movidesk recusou o token (HTTP {st}). Rode Trocar_Credenciais.bat e abra o Guardião de novo "
                    f"(ou confira 'autenticacao' no config.json).", max(base, 60.0))
            elif st == 429:
                espera = segundos_retry_after(resp, 60.0)
                self.estado.definir_status(
                    f"Limite de requisições do Movidesk atingido; nova tentativa em {int(espera)} s.", False)
                log.warning("O Movidesk respondeu 429; aguardando %d s.", int(espera))
                return None, espera
            elif st == 400 and self.variante < len(EXPANDS_FILA) - 1:
                self.variante += 1
                self.proxima_subida = self.relogio() + self.RETORNAR_AO_COMPLETO_S
                log.warning("O Movidesk recusou a consulta (HTTP 400); tentando um formato mais simples (%d/%d).",
                            self.variante + 1, len(EXPANDS_FILA))
                if self.variante == len(EXPANDS_FILA) - 1:
                    self.estado.definir_aviso(
                        "consulta", "Consulta simplificada: o Movidesk recusou ler o relato do cliente, então o filtro "
                                    "só enxerga assunto, categoria e serviço (pode perder tickets). Veja logs/guardiao.log.")
                return None, 1.0
            else:
                if st == 400:
                    log.error("Consulta recusada pelo Movidesk (HTTP 400): %s", resumo_corpo(resp))
                return None, self._falha(f"Erro na API do Movidesk (HTTP {st}). Veja logs/guardiao.log.", base)

        return acumulado, None

    def executar_ciclo(self):
        """Uma consulta completa. Devolve quantos segundos esperar até a próxima."""
        base = float(self.cfg["intervalo_fila_segundos"])
        self._tentar_formato_completo()
        try:
            lista, espera_erro = self._coletar_fila_paginada(base)
        except requests.exceptions.RequestException as e:
            return self._falha(f"Não consegui falar com o Movidesk: {descrever_erro(e)}. Tentando de novo...", base)
        except Exception:
            log.exception("Erro inesperado ao consultar a fila")
            return self._falha("Erro inesperado ao consultar o Movidesk (veja logs/guardiao.log).", base)

        if espera_erro is not None:
            return espera_erro

        try:
            relevantes, rotina, descartados = self._classificar(lista)
            novos = self._detectar_novos(relevantes)
        except Exception:
            log.exception("Erro ao processar os tickets")
            return self._falha("Erro inesperado ao processar os tickets (veja logs/guardiao.log).", base)

        # O painel é o canal de reserva: atualiza ANTES de falar com o Discord (que pode demorar ou falhar).
        self.estado.definir_fila(relevantes, descartados, rotina)
        self.falhas_consecutivas = 0
        self._ultima_falha = None
        de_rotina = f"{len(rotina)} só no painel, " if rotina else ""
        self.estado.definir_status(
            f"Online — fila atualizada às {agora_br():%H:%M:%S} "
            f"({len(relevantes)} relevante(s), {de_rotina}{len(descartados)} fora do filtro)", True)
        self._avisos_da_consulta(len(lista))
        try:
            self._enviar_alertas(novos)
        except Exception:
            log.exception("Erro inesperado ao enviar alertas ao Discord")
        if self.historico.sujo:  # gravação que falhou antes (OneDrive/antivírus): tenta de novo a cada ciclo
            self.historico.salvar()
        self._atualizar_aviso_discord()
        return base

    def _falha(self, mensagem, base):
        self.falhas_consecutivas += 1
        self.estado.definir_status(mensagem, False)
        if mensagem != self._ultima_falha or self.falhas_consecutivas % 20 == 0:
            log.warning(mensagem)
        self._ultima_falha = mensagem
        return min(base * (2 ** min(self.falhas_consecutivas - 1, 10)), 300.0)

    def _avisos_da_consulta(self, quantos):
        if self.variante < len(EXPANDS_FILA) - 1:
            self.estado.definir_aviso("consulta", "")
        limite = self.cfg["tamanho_fila"]
        if quantos >= limite:
            dica = "" if limite >= 500 else " Se isso é normal aí, aumente 'tamanho_fila' (máximo 500) no config.json."
            self.estado.definir_aviso(
                "fila_cheia", f"A consulta devolveu {quantos} tickets em aberto (o limite configurado): "
                              f"os mais antigos podem não aparecer.{dica}")
        else:
            self.estado.definir_aviso("fila_cheia", "")

    # ---- classificação ------------------------------------------------------------------
    def _classificar(self, lista):
        relevantes, rotina, descartados = [], [], []
        for bruto in lista:
            try:  # um ticket esquisito nunca pode silenciar a fila inteira
                st_norm = normalizar_texto(bruto.get("status") or "")
                bst_norm = normalizar_texto(bruto.get("baseStatus") or "")
                if st_norm in _STATUS_ENCERRADOS or bst_norm in _STATUS_ENCERRADOS:
                    continue
                if not self.cfg.get("incluir_n1_na_fila", True) and bruto.get("owner") is not None:
                    continue
                item = extrair_ticket(bruto, self.cfg["url_base_movidesk"])
                if item is None:
                    continue
                texto = normalizar_texto(
                    f"{item['assunto']} {item['categoria']} {item['servico']} {item['descricao']}")
                c = self.classificador.classificar(texto)
            except Exception:
                tid = bruto.get("id") if isinstance(bruto, dict) else "?"
                if tid not in self._ignorados:
                    self._ignorados.add(tid)
                    log.exception("Ticket #%s ignorado: formato inesperado", tid)
                continue
            item["grupos"], item["termos"] = c.grupos, c.termos
            if c.relevante:
                relevantes.append(item)
            elif getattr(c, "so_painel", False):
                rotina.append(item)
            else:
                item["motivo"] = MOTIVOS_DESCARTE.get(c.motivo, c.motivo)
                descartados.append(item)
            if self.diagnostico:
                self.diagnostico.registrar(item, c)
        return relevantes, rotina, descartados

    # ---- alertas ------------------------------------------------------------------------
    def _detectar_novos(self, relevantes):
        """Rápido e sem rede: decide quais tickets são novos e avisa o painel. Devolve os que faltam
        enviar ao Discord (mais recentes primeiro)."""
        novos = [t for t in relevantes
                 if t["id"] not in self.historico.ids and t["id"] not in self.desistidos]

        if self.baseline_pendente:  # 1ª leitura sem histórico: registra sem alertar
            self.baseline_pendente = False
            for t in novos:
                self.historico.adicionar(t["id"])
            self.historico.salvar()  # grava mesmo vazio: a partir daqui "o histórico existe"
            if novos:
                log.info("Primeira carga: %d ticket(s) que já estavam na fila foram registrados sem alerta.",
                         len(novos))
            return []

        for t in reversed(novos):  # painel: 1 alerta por ticket novo, mesmo que o Discord falhe
            if t["id"] not in self.anunciados:
                self.anunciados.add(t["id"])
                self.estado.registrar_alerta(t)
        return novos

    def _enviar_alertas(self, novos):
        if not novos:
            self.discord_falhas = 0  # nada pendente: não há problema "ativo" a sinalizar
            self.discord_espera_ate = 0.0
            return
        if self.webhook_invalido and not self._revalidar_webhook():
            return
        if self.relogio() < self.discord_espera_ate:
            return  # falha recente: respeita a espera antes de insistir (e não trava a fila)

        limite = self.cfg["max_alertas_por_ciclo"]
        individuais, resto = novos[:limite], novos[limite:]
        for t in individuais:
            res = enviar_discord(self.webhook, montar_payload_alerta(t, self.cfg["discord_detalhe"]),
                                 dormir=self.dormir)
            if self._tratar_envio(t, res) in ("transitoria", "webhook_invalido"):
                return  # não insiste nos demais neste ciclo: ficam pendentes para a próxima tentativa
        if resto and not self.cfg.get("discord_resumos", False):
            for t in resto:
                self.historico.adicionar(t["id"])
            log.info("Ignorados %d ticket(s) excedentes no resumo do Discord (exibidos apenas no painel).", len(resto))
            return
        for lote in dividir_resumos(resto):
            res = enviar_discord(self.webhook, montar_payload_resumo(lote), dormir=self.dormir)
            if not res.ok:
                self._tratar_falha_do_resumo(res, lote)
                return
            for t in lote:
                self.historico.adicionar(t["id"])
            self._discord_ok()
            log.info("Resumo enviado ao Discord (%d tickets).", len(lote))

    def _tratar_envio(self, t, res):
        """Registra o resultado de um alerta. Devolve: ok | recusado | transitoria | webhook_invalido."""
        if res.ok:
            self.historico.adicionar(t["id"])
            self._discord_ok()
            log.info("Alerta enviado ao Discord: #%s", t["id"])
            return "ok"
        if res.permanente and res.status in (401, 404):
            self._marcar_webhook_invalido(res)
            return "webhook_invalido"
        if res.permanente:  # o Discord recusou ESTA mensagem (ex.: HTTP 400): repetir não adianta
            self.desistidos.add(t["id"])
            log.error("Discord recusou o alerta do ticket #%s: %s", t["id"], res.detalhe)
            return "recusado"
        self._discord_falhou(res, f"o alerta do ticket #{t['id']}")
        return "transitoria"

    def _tratar_falha_do_resumo(self, res, lote):
        if res.permanente and res.status in (401, 404):
            self._marcar_webhook_invalido(res)
        elif res.permanente:
            self.desistidos.update(t["id"] for t in lote)
            log.error("Discord recusou o resumo de %d tickets: %s", len(lote), res.detalhe)
        else:
            self._discord_falhou(res, "o resumo de tickets")

    def _discord_ok(self):
        self.discord_falhas = 0
        self.discord_espera_ate = 0.0

    def _discord_falhou(self, res, o_que):
        """Disjuntor: após uma falha transitória, espera 30 s, 1, 2, 4 e no máximo 5 min antes de tentar
        de novo. Nunca desiste (o alerta continua pendente enquanto o ticket estiver na fila)."""
        self.discord_falhas += 1
        espera = min(30 * 2 ** min(self.discord_falhas - 1, 4), 300)
        self.discord_espera_ate = self.relogio() + espera
        log.warning("Falha ao enviar %s ao Discord (%s); nova tentativa em %d s.", o_que, res.detalhe, espera)

    def _marcar_webhook_invalido(self, res):
        self.webhook_invalido = True
        self.proxima_revalidacao = self.relogio() + self.REVALIDAR_WEBHOOK_S
        log.error("Discord: %s. Os alertas ficam pendentes; vou conferir o webhook de novo em %d min.",
                  res.detalhe, self.REVALIDAR_WEBHOOK_S // 60)

    def _revalidar_webhook(self):
        """Webhook marcado como inválido: confere de tempos em tempos (GET, sem postar mensagem)."""
        if self.relogio() < self.proxima_revalidacao:
            return False
        res = validar_webhook(self.webhook)
        if res.ok:
            self.webhook_invalido = False
            log.info("O webhook do Discord voltou a responder; retomando os alertas.")
            return True
        self.proxima_revalidacao = self.relogio() + self.REVALIDAR_WEBHOOK_S
        return False

    def _atualizar_aviso_discord(self):
        if self.webhook_invalido:
            texto = ("Discord: webhook inválido ou removido — os alertas NÃO estão sendo enviados. "
                     "Rode Trocar_Credenciais.bat e abra o Guardião de novo.")
        elif self.desistidos:
            texto = f"Discord: {len(self.desistidos)} alerta(s) recusado(s) pelo Discord (veja logs/guardiao.log)."
        elif self.discord_falhas > 0:
            texto = "Discord instável: reenviando alerta(s) pendente(s)..."
        else:
            texto = ""
        self.estado.definir_aviso("discord", texto)


# ---- placar de produtividade ---------------------------------------------------------
_STATUS_BASE_CONCLUIDO = {"resolved", "closed"}
_STATUS_CONCLUIDO = {"resolvido", "resolvida", "fechado", "fechada", "concluido", "concluida"}


def ticket_esta_concluido(t):
    return (normalizar_texto(t.get("baseStatus") or "") in _STATUS_BASE_CONCLUIDO
            or normalizar_texto(t.get("status") or "") in _STATUS_CONCLUIDO)


def resolver_responsavel(donos, alvo):
    """Descobre QUAIS responsáveis (por id) correspondem ao analista configurado.

    donos: {id: {"nome_norm": ..., "email": ...}} dos responsáveis vistos nos tickets concluídos.
    Devolve (conjunto_de_ids, aviso). Nada de busca por pedaço de nome: 'Ana Souza' não vira
    'Mariana Souza'. Por nome, só vale igualdade exata ou — se houver um único candidato — todas as
    palavras do nome informado presentes no nome do responsável. Com ambiguidade, avisa e pede o e-mail.
    """
    alvo = (alvo or "").strip()
    if not alvo:
        return set(), "Analista não configurado."
    if "@" in alvo:
        email = alvo.lower()
        ids = {i for i, o in donos.items() if o["email"] == email or i.lower() == email}
        if ids:
            return ids, ""
        return set(), (f"Nenhum ticket concluído no período com responsável '{alvo}'. "
                       f"Confira o e-mail (ou se há tickets concluídos).")
    alvo_norm = normalizar_texto(alvo)
    exatos = {i for i, o in donos.items() if o["nome_norm"] == alvo_norm}
    if len(exatos) == 1:
        return exatos, ""
    if len(exatos) > 1:
        return exatos, "Há mais de um responsável com esse nome; use seu e-mail em Trocar_Credenciais.bat."
    palavras = set(alvo_norm.split())
    parciais = {i for i, o in donos.items()
                if len(palavras) >= 2 and palavras <= set(o["nome_norm"].split())}
    if len(parciais) == 1:
        return parciais, ""
    if len(parciais) > 1:
        return set(), ("O nome configurado combina com mais de um responsável; "
                       "use seu e-mail em Trocar_Credenciais.bat.")
    return set(), (f"Nenhum ticket concluído no período com responsável '{alvo}'. "
                   f"Confira o nome (o ideal é usar seu e-mail).")


class ErroColeta(Exception):
    pass


class LimiteExcedido(ErroColeta):
    def __init__(self, espera):
        super().__init__("limite de requisições")
        self.espera = espera


class MonitorMetricas:
    """Placar: quantos tickets o analista concluiu hoje / na semana / no mês."""

    def __init__(self, cfg, cliente, analista, estado, dormir=time.sleep, agora=agora_br):
        self.cfg = cfg
        self.cliente = cliente
        self.analista = analista
        self.estado = estado
        self.dormir = dormir
        self.agora = agora
        self.usar_basestatus = True  # lembra se a API aceitou 'baseStatus' no filtro
        self._ultima_falha = None

    def _filtro(self, inicio_utc):
        if self.usar_basestatus:
            status = ("(baseStatus eq 'Resolved' or baseStatus eq 'Closed' "
                      "or status eq 'Resolvido' or status eq 'Fechado')")
        else:
            status = "(status eq 'Resolvido' or status eq 'Fechado')"
        filtro = f"{status} and lastUpdate ge {inicio_utc}"
        extra = self.cfg["filtro_extra_metricas"].strip()
        return f"({filtro}) and ({extra})" if extra else filtro

    def _coletar(self, inicio_utc):
        """Baixa os tickets concluídos da janela. Devolve (lista, completo)."""
        tamanho, maximo = 100, self.cfg["max_paginas_metricas"]
        tickets, pagina = [], 0
        while pagina < maximo:
            params = {
                "$select": "id,status,baseStatus,resolvedIn,closedIn,lastUpdate",
                "$expand": "owner($select=id,businessName,email)",
                "$filter": self._filtro(inicio_utc),
                "$orderby": "lastUpdate desc",
                "$top": tamanho,
                "$skip": pagina * tamanho,
            }
            resp = self.cliente.get_tickets(params, timeout=20)
            if resp.status_code == 400 and self.usar_basestatus:
                self.usar_basestatus = False  # esta conta não aceita baseStatus no filtro
                continue
            if resp.status_code == 429:
                raise LimiteExcedido(segundos_retry_after(resp, 60.0))
            if resp.status_code != 200:
                raise ErroColeta(f"HTTP {resp.status_code}")
            lote = resp.json()
            if not isinstance(lote, list):
                raise ErroColeta("resposta inesperada")
            tickets.extend(lote)
            if len(lote) < tamanho:
                return tickets, True
            pagina += 1
            if pagina < maximo:
                self.dormir(self.cfg["pausa_entre_paginas_segundos"])  # respeita o limite de 10 req/min
        return tickets, False  # parou no limite de páginas com a última página cheia

    def executar_ciclo(self):
        intervalo = float(self.cfg["intervalo_metricas_segundos"])
        agora = self.agora()
        inicio_hoje = agora.replace(hour=0, minute=0, second=0, microsecond=0)
        inicio_semana = inicio_hoje - timedelta(days=inicio_hoje.weekday())
        inicio_mes = inicio_hoje.replace(day=1)
        inicio_busca = min(inicio_mes, inicio_semana) - timedelta(days=1)
        inicio_utc = inicio_busca.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        try:
            tickets, completo = self._coletar(inicio_utc)
        except LimiteExcedido as e:
            return self._falha("Limite de requisições do Movidesk atingido", max(e.espera, 60.0))
        except ErroColeta as e:
            return self._falha(f"Falha na consulta ({e})", intervalo)
        except requests.exceptions.RequestException as e:
            return self._falha(f"Não consegui falar com o Movidesk: {descrever_erro(e)}", intervalo)
        except Exception:
            log.exception("Erro inesperado ao calcular o placar")
            return self._falha("Erro inesperado (veja logs/guardiao.log)", intervalo)

        donos = {}
        for t in tickets:
            o = t.get("owner")
            if isinstance(o, dict) and o.get("id") is not None:
                donos[str(o["id"])] = {"nome_norm": normalizar_texto(o.get("businessName") or ""),
                                       "email": str(o.get("email") or "").strip().lower()}
        ids_alvo, aviso = resolver_responsavel(donos, self.analista)

        hoje, semana, mes = set(), set(), set()
        for t in tickets:
            o = t.get("owner")
            if not ticket_esta_concluido(t) or not isinstance(o, dict) or str(o.get("id")) not in ids_alvo:
                continue
            # prioriza a data efetiva da resolução, depois o fechamento, depois a última atualização
            ref = converter_iso_para_brasilia(t.get("resolvedIn") or t.get("closedIn") or t.get("lastUpdate"))
            if ref is None:
                continue
            tid = t.get("id")
            if ref >= inicio_hoje:
                hoje.add(tid)
            if ref >= inicio_semana:
                semana.add(tid)
            if ref >= inicio_mes:
                mes.add(tid)

        if not completo:
            aviso = (aviso + " " if aviso else "") + (
                f"Placar possivelmente incompleto: há mais tickets concluídos no período do que o limite de "
                f"{self.cfg['max_paginas_metricas']} páginas (veja 'filtro_extra_metricas' no README).")
        self.estado.atualizar_metricas(
            analista=self.analista, hoje=len(hoje), semana=len(semana), mes=len(mes),
            atualizado_em=agora.strftime("%H:%M:%S"), incompleto=not completo,
            aviso=aviso, erro="", ids=sorted(ids_alvo))
        self._ultima_falha = None
        return intervalo

    def _falha(self, motivo, espera):
        """Mantém os números anteriores (nunca publica resultado parcial) e sinaliza o problema."""
        self.estado.atualizar_metricas(erro=f"{motivo}; mantendo os últimos valores calculados.")
        if motivo != self._ultima_falha:
            log.warning("Placar não atualizado: %s", motivo)
        self._ultima_falha = motivo
        return espera



_STATUS_ENCERRADOS = {"resolved", "closed", "resolvido", "resolvida", "fechado", "fechada",
                      "encerrado", "encerrada", "cancelado", "cancelada", "cancelled", "canceled"}


def _identificar_nivel_ticket(bruto, niveis_cfg):
    """Tenta identificar N1, N2 ou N3 pela equipe, assunto ou serviço do ticket."""
    equipe = _texto(bruto.get("ownerTeam"))
    assunto = _texto(bruto.get("subject"))
    servico = " ".join(
        _texto(bruto.get(k)) for k in ("serviceFirstLevel", "serviceSecondLevel", "serviceThirdLevel")
    )
    base_norm = normalizar_texto(f"{equipe} {servico} {assunto}")
    for nv in niveis_cfg:
        for pat in nv["padroes"]:
            p_norm = normalizar_texto(pat)
            if p_norm and re.search(r"\b" + re.escape(p_norm) + r"\b", base_norm):
                return nv["nivel"], (equipe or "Sem equipe")
    return None, (equipe or "Sem equipe")


class MonitorBacklogNiveis:
    """Visões separadas de demandas em aberto por nível (N1, N2, N3), com equipes, responsáveis e detalhes."""

    def __init__(self, cfg, cliente, estado, agora=agora_br):
        self.cfg = cfg
        self.cliente = cliente
        self.estado = estado
        self.agora = agora

    def executar_ciclo(self):
        intervalo = float(self.cfg.get("intervalo_backlog_segundos", 600))
        agora = self.agora()
        niveis_cfg = self.cfg.get("niveis_backlog") or NIVEIS_BACKLOG_PADRAO
        buckets = {
            nv["nivel"]: {
                "nivel": nv["nivel"],
                "total": 0,
                "sem_responsavel": 0,
                "responsaveis": {},
                "demandas": [],
            }
            for nv in niveis_cfg
        }

        try:
            resp = self.cliente.get_tickets({
                "$select": "id,subject,status,baseStatus,urgency,createdDate,ownerTeam,serviceFirstLevel,serviceSecondLevel,serviceThirdLevel",
                "$expand": "owner($select=businessName),clients($select=businessName)",
                "$filter": "status ne 'Fechado' and status ne 'Cancelado'",
                "$orderby": "id desc",
                "$top": 100,
            }, timeout=20)
            if resp.status_code == 429:
                espera = segundos_retry_after(resp, 60.0)
                self.estado.atualizar_backlog_niveis({
                    "atualizado_em": agora.strftime("%H:%M:%S"),
                    "erro": "Limite de requisições do Movidesk atingido na visão N1/N2/N3.",
                    "niveis": [buckets[nv["nivel"]] for nv in niveis_cfg],
                })
                return max(espera, 60.0)
            if resp.status_code != 200:
                self.estado.atualizar_backlog_niveis({
                    "atualizado_em": agora.strftime("%H:%M:%S"),
                    "erro": f"Não foi possível atualizar as visões N1/N2/N3 (HTTP {resp.status_code}).",
                    "niveis": [buckets[nv["nivel"]] for nv in niveis_cfg],
                })
                return intervalo

            lote = resp.json()
            if not isinstance(lote, list):
                lote = []

            for bruto in lote:
                if not isinstance(bruto, dict):
                    continue
                st_norm = normalizar_texto(bruto.get("status") or "")
                bst_norm = normalizar_texto(bruto.get("baseStatus") or "")
                if st_norm in _STATUS_ENCERRADOS or bst_norm in _STATUS_ENCERRADOS:
                    continue

                nivel_nome, equipe_nome = _identificar_nivel_ticket(bruto, niveis_cfg)
                if not nivel_nome or nivel_nome not in buckets:
                    continue

                try:
                    tid = int(bruto.get("id"))
                except (TypeError, ValueError):
                    continue

                dono = bruto.get("owner")
                if isinstance(dono, dict) and _texto(dono.get("businessName")):
                    resp_nome = _texto(dono.get("businessName"))
                else:
                    resp_nome = "Sem responsável"

                equipe_limpa = equipe_nome if (equipe_nome and equipe_nome != "Sem equipe") else "Sem equipe"
                clientes = bruto.get("clients")
                primeiro = clientes[0] if isinstance(clientes, list) and clientes and isinstance(clientes[0], dict) else {}
                cliente_nome = _texto(primeiro.get("businessName"), "—")
                assunto = _texto(bruto.get("subject"), "Sem assunto")
                urgencia = _texto(bruto.get("urgency"), "Não definida")
                data_fmt = formatar_data_brasil(bruto.get("createdDate"))

                b = buckets[nivel_nome]
                b["total"] += 1
                if resp_nome == "Sem responsável":
                    b["sem_responsavel"] += 1

                chave_resp = (resp_nome, equipe_limpa)
                b["responsaveis"][chave_resp] = b["responsaveis"].get(chave_resp, 0) + 1

                if len(b["demandas"]) < 30:
                    b["demandas"].append({
                        "id": tid,
                        "assunto": assunto,
                        "responsavel": resp_nome,
                        "equipe": equipe_limpa,
                        "cliente": cliente_nome,
                        "urgencia": urgencia,
                        "data_abertura": data_fmt,
                        "link": f"{self.cfg['url_base_movidesk']}/Ticket/Edit/{tid}",
                    })

            lista_final = []
            for nv in niveis_cfg:
                b = buckets[nv["nivel"]]
                resp_ordenados = [
                    {"nome": k[0], "equipe": k[1], "qtd": v}
                    for k, v in sorted(b["responsaveis"].items(), key=lambda x: (-x[1], x[0][0]))
                ]
                lista_final.append({
                    "nivel": b["nivel"],
                    "total": b["total"],
                    "sem_responsavel": b["sem_responsavel"],
                    "responsaveis": resp_ordenados[:10],
                    "demandas": b["demandas"],
                })

            self.estado.atualizar_backlog_niveis({
                "atualizado_em": agora.strftime("%H:%M:%S"),
                "erro": "",
                "niveis": lista_final,
            })
        except requests.exceptions.RequestException as e:
            self.estado.atualizar_backlog_niveis({
                "atualizado_em": agora.strftime("%H:%M:%S"),
                "erro": f"Falha de rede ao consultar N1/N2/N3 ({descrever_erro(e)}).",
                "niveis": [buckets[nv["nivel"]] for nv in niveis_cfg],
            })
        except Exception:
            log.exception("Erro inesperado nas visões de backlog N1/N2/N3")
            self.estado.atualizar_backlog_niveis({
                "atualizado_em": agora.strftime("%H:%M:%S"),
                "erro": "Erro inesperado ao montar visões N1/N2/N3 (veja logs/guardiao.log).",
                "niveis": [buckets[nv["nivel"]] for nv in niveis_cfg],
            })
        return intervalo


def executar_em_loop(nome, executar_ciclo, parar):
    """Roda 'executar_ciclo' repetidamente; um erro inesperado nunca derruba a thread."""
    while not parar.is_set():
        try:
            espera = executar_ciclo()
        except Exception:
            log.exception("Erro inesperado no ciclo '%s'", nome)
            espera = 60.0
        parar.wait(max(float(espera), 0.5))


# =====================================================================================
# 7) SERVIDOR LOCAL (painel)
# =====================================================================================
def _ip_rede_privada(ip_str):
    import ipaddress
    try:
        ip = ipaddress.ip_address((ip_str or "").strip())
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def criar_app(estado, caminho_painel=ARQUIVO_PAINEL, cfg=None):
    from flask import Flask, abort, jsonify, make_response, request

    with open(caminho_painel, "r", encoding="utf-8") as f:
        html_painel = f.read()

    cfg_local = cfg or getattr(estado, "_cfg", {}) or {}
    host_bind = (cfg_local.get("host_painel") or "127.0.0.1").strip()
    pin_esperado = str(cfg_local.get("pin_painel") or "").strip()
    modo_rede_local = host_bind not in ("127.0.0.1", "localhost", "::1")

    app = Flask(__name__, static_folder=None)
    hosts_permitidos = {"127.0.0.1", "localhost"}

    @app.before_request
    def validar_acesso():
        # Em modo LAN, exige que o cliente esteja em IP privado/loopback
        if modo_rede_local and not _ip_rede_privada(request.remote_addr):
            abort(403)

        # Em modo estritamente local, mantém validação estrita de Host contra DNS rebinding;
        # em modo rede local (0.0.0.0), aceita IP/hostname local além de 127.0.0.1/localhost
        host = (request.host or "").strip().lower()
        nome = host[:host.index("]") + 1] if host.startswith("[") else host.rsplit(":", 1)[0]
        if not modo_rede_local and nome not in hosts_permitidos:
            abort(403)

        # Se um PIN estiver configurado no config.json, exige PIN válido (via query ?pin=, cabeçalho X-Painel-Pin ou cookie)
        if pin_esperado:
            pin_enviado = (
                request.args.get("pin")
                or request.headers.get("X-Painel-Pin")
                or request.cookies.get("guardiao_pin")
                or ""
            ).strip()
            if pin_enviado != pin_esperado:
                abort(401)

    @app.after_request
    def cabecalhos_de_seguranca(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        resp.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        return resp

    @app.route("/")
    def index():
        nonce = secrets.token_urlsafe(16)  # permite só o script/estilo desta página (sem 'unsafe-inline')
        resp = make_response(html_painel.replace("__NONCE__", nonce))
        if pin_esperado and request.args.get("pin", "").strip() == pin_esperado:
            resp.set_cookie("guardiao_pin", pin_esperado, httponly=True, samesite="Lax")
        resp.headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'")
        return resp

    @app.route("/api/dados")
    def api_dados():
        return jsonify(estado.snapshot())

    @app.route("/favicon.ico")
    def favicon():
        return "", 204

    return app


def porta_livre(host, porta):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, porta))
            return True
        except OSError:
            return False


# =====================================================================================
# 8) CREDENCIAIS (Gerenciador de Credenciais do Windows via 'keyring')
# =====================================================================================
def _keyring():
    try:
        import keyring
        return keyring
    except Exception:
        return None


def _keyring_disponivel():
    """True se a biblioteca 'keyring' está instalada E existe um cofre utilizável neste computador."""
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.get_password(SERVICO_KEYRING, "__teste__")
        return True
    except Exception:
        return False


def _winreg():
    if os.name != "nt":
        return None
    try:
        import winreg
        return winreg
    except ImportError:
        return None


def _ler_registro_legado(nome):
    """Valor gravado pela versão 2 (variável de ambiente do usuário, em texto puro)."""
    wr = _winreg()
    if not wr:
        return ""
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, "Environment") as chave:
            valor, _ = wr.QueryValueEx(chave, nome)
            return str(valor).strip()
    except OSError:
        return ""


def _apagar_registro_legado(nome):
    wr = _winreg()
    if not wr:
        return False
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, "Environment", 0, wr.KEY_SET_VALUE) as chave:
            wr.DeleteValue(chave, nome)
        return True
    except OSError:
        return False


def ler_segredo(nome):
    """(valor, fonte). Ordem: keyring -> variável de ambiente -> registro antigo (v2)."""
    kr = _keyring()
    if kr is not None:
        try:
            valor = kr.get_password(SERVICO_KEYRING, nome)
            if valor and valor.strip():
                return valor.strip(), "keyring"
        except Exception as e:
            log.debug("keyring indisponível: %s", type(e).__name__)
    valor = os.environ.get(nome, "").strip()
    if valor:
        return valor, "ambiente"
    valor = _ler_registro_legado(nome)
    if valor:
        return valor, "registro"
    return "", ""


def salvar_segredo(nome, valor):
    """Guarda no Gerenciador de Credenciais. True se ficou guardado de forma persistente e segura."""
    os.environ[nome] = valor  # vale para este processo em qualquer caso
    kr = _keyring()
    if kr is None:
        return False
    try:
        kr.set_password(SERVICO_KEYRING, nome, valor)
        return kr.get_password(SERVICO_KEYRING, nome) == valor
    except Exception as e:
        log.warning("Não consegui usar o Gerenciador de Credenciais (%s).", type(e).__name__)
        return False


def mascarar(valor):
    if not valor:
        return "(vazio)"
    return "****" + valor[-4:] if len(valor) > 8 else "*" * len(valor)


def _erro_formato_webhook(valor):
    if re.match(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+$", valor):
        return ""
    return "URL inválida. Deve ser parecida com https://discord.com/api/webhooks/123456/abcdef"


def _pedir(rotulo, atual="", secreto=False, validar=None):
    while True:
        sufixo = f" [Enter mantém {mascarar(atual) if secreto else atual}]" if atual else ""
        prompt = f"\n{rotulo}{sufixo}: "
        try:
            valor = (getpass.getpass(prompt) if secreto else input(prompt)).strip()
        except EOFError:
            raise SystemExit("Entrada encerrada.") from None
        if not valor and atual:
            return atual
        if not valor:
            print("   [!] Este campo é obrigatório.")
            continue
        erro = validar(valor) if validar else ""
        if erro:
            print(f"   [!] {erro}")
            continue
        if secreto:
            print(f"   Recebido: {mascarar(valor)} ({len(valor)} caracteres)")
        return valor


def testar_token(cfg, token):
    """Consulta mínima só para conferir o token. Devolve (ok, mensagem)."""
    try:
        r = ClienteMovidesk(cfg, token).get_tickets(
            {"$select": "id", "$filter": cfg["filtro_fila"], "$top": 1}, timeout=15)
    except requests.exceptions.RequestException as e:
        return False, f"sem conexão ({descrever_erro(e)})"
    if r.status_code == 200:
        return True, "token aceito"
    if r.status_code in (401, 403):
        return False, f"token recusado (HTTP {r.status_code})"
    return False, f"resposta inesperada do Movidesk (HTTP {r.status_code})"


def configurar_credenciais(cfg, apenas_faltantes=False):
    """Pergunta (e guarda) token, webhook e analista. Devolve {nome: valor}."""
    print("=" * 72)
    print(" CONFIGURAÇÃO — GUARDIÃO PROTHEUS")
    if _keyring_disponivel():
        print(" Token e webhook ficam no Gerenciador de Credenciais do Windows (criptografado).")
    else:
        print(" [!] Não consegui acessar o Gerenciador de Credenciais (a biblioteca 'keyring' não está")
        print("     instalada ou o acesso foi bloqueado). Rode Instalar_Dependencias.bat. Sem isso, o que")
        print("     você digitar vale só enquanto esta janela estiver aberta.")
    print(" (A digitação do token e do webhook fica oculta: cole com clique direito e Enter.)")
    print("=" * 72)

    atuais = {n: ler_segredo(n) for n in NOMES_CREDENCIAIS}
    valores = {n: atuais[n][0] for n in NOMES_CREDENCIAIS}
    alterados = set()

    perguntas = (
        (VAR_TOKEN, "1. TOKEN da API do Movidesk", True, None),
        (VAR_WEBHOOK, "2. URL do Webhook do Discord", True, _erro_formato_webhook),
        (VAR_ANALISTA, "3. Seu E-MAIL no Movidesk (ou NOME COMPLETO igual ao cadastro)", False, None),
    )
    for nome, rotulo, secreto, validar in perguntas:
        if apenas_faltantes and valores[nome]:
            continue
        novo = _pedir(rotulo, valores[nome], secreto, validar)
        if novo != valores[nome]:
            alterados.add(nome)
        valores[nome] = novo

    persistidos = {}
    for nome in NOMES_CREDENCIAIS:
        precisa = nome in alterados or (atuais[nome][1] not in ("keyring", "") and valores[nome])
        if precisa:
            persistidos[nome] = salvar_segredo(nome, valores[nome])
        elif valores[nome]:
            os.environ[nome] = valores[nome]
    if persistidos and all(persistidos.values()):
        print("\n[OK] Configuração guardada com segurança no seu perfil do Windows.")
    elif persistidos:
        print("\n[!] Não consegui guardar tudo no Gerenciador de Credenciais: o que você digitou vale só até "
              "fechar esta janela. Rode Instalar_Dependencias.bat e depois Trocar_Credenciais.bat.")

    registrar_segredo(valores[VAR_TOKEN])
    registrar_segredo(valores[VAR_WEBHOOK])
    if VAR_TOKEN in alterados and requests is not None:
        ok, msg = testar_token(cfg, valores[VAR_TOKEN])
        print(f"   Movidesk: {msg}" + ("" if ok else "  <-- confira o token"))
    if VAR_WEBHOOK in alterados and requests is not None:
        res = validar_webhook(valores[VAR_WEBHOOK])
        if res.ok:
            envio = enviar_discord(valores[VAR_WEBHOOK], {
                "username": "Guardião Protheus",
                "content": f"✅ **Guardião Protheus v{VERSAO} configurado!** (Analista: **{valores[VAR_ANALISTA]}**)"})
            print("   Discord: mensagem de teste enviada." if envio.ok else f"   Discord: {envio.detalhe}")
        else:
            print(f"   Discord: {res.detalhe}  <-- confira a URL do webhook")

    _oferecer_limpeza_registro()
    return valores


def _oferecer_limpeza_registro():
    """A versão 2 guardava tudo em texto puro no registro do Windows. Oferece apagar essas cópias, mas só
    daquilo que JÁ está no Gerenciador de Credenciais (nunca apaga a única cópia). A oferta vale mesmo
    quando o usuário só deu Enter em tudo: os valores podem ter sido migrados na abertura do programa."""
    kr = _keyring()
    if kr is None:
        return
    antigos = []
    for n in NOMES_CREDENCIAIS:
        if not _ler_registro_legado(n):
            continue
        try:
            guardado = kr.get_password(SERVICO_KEYRING, n)
        except Exception:
            guardado = None
        if guardado:
            antigos.append(n)
    if not antigos:
        return
    print("\nEncontrei cópias ANTIGAS e inseguras (texto puro) nas variáveis de ambiente do Windows:")
    for n in antigos:
        print(f"   - {n}")
    try:
        resp = input("Apagar essas cópias antigas agora? [S/n]: ").strip().lower()
    except EOFError:
        return
    if resp in ("", "s", "sim", "y", "yes"):
        for n in antigos:
            print(f"   {n}: " + ("removida" if _apagar_registro_legado(n) else "não foi possível remover"))
        print("   (Programas já abertos continuam vendo as variáveis antigas até você sair do Windows e entrar de novo.)")


def obter_credenciais(cfg):
    """Lê as credenciais salvas; pergunta só o que faltar. Migra cópias antigas para o keyring."""
    lidas = {n: ler_segredo(n) for n in NOMES_CREDENCIAIS}
    if not all(v for v, _ in lidas.values()):
        valores = configurar_credenciais(cfg, apenas_faltantes=True)
    else:
        valores = {n: v for n, (v, _) in lidas.items()}
        inseguras = [n for n, (_, fonte) in lidas.items() if fonte in ("ambiente", "registro")]
        if inseguras and _keyring() is not None:
            migradas = []
            for n in inseguras:
                if not salvar_segredo(n, valores[n]):
                    break  # keyring sem backend: não adianta insistir (e evita repetir o aviso)
                migradas.append(n)
            if migradas:
                print("[INFO] Credenciais copiadas para o Gerenciador de Credenciais do Windows. "
                      "Para apagar as cópias antigas (texto puro), rode Trocar_Credenciais.bat.")
    registrar_segredo(valores[VAR_TOKEN])
    registrar_segredo(valores[VAR_WEBHOOK])
    return valores[VAR_TOKEN], valores[VAR_WEBHOOK], valores[VAR_ANALISTA]


# =====================================================================================
# 9) PROGRAMA PRINCIPAL
# =====================================================================================
def _argumentos(argv):
    p = argparse.ArgumentParser(description="Guardião Protheus — monitor da fila do Movidesk")
    p.add_argument("--config", action="store_true", help="(re)configura token, webhook e analista")
    p.add_argument("--open-browser", action="store_true", dest="open_browser", help="abre o painel no navegador")
    p.add_argument("--diagnostico", action="store_true", help="grava diagnostico_filtro.csv")
    p.add_argument("--arquivo-config", default=None, help="caminho de outro config.json")
    p.add_argument("--debug", action="store_true", help="log mais detalhado")
    p.add_argument("--versao", action="version", version=f"Guardião Protheus v{VERSAO}")
    return p.parse_args(argv)


def _ajustar_console():
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors="replace")  # nunca derruba o programa por causa de acentos/emoji
        except Exception:
            pass


def desativar_selecao_do_console():
    """Windows: clicar na janela do console entra no "modo de seleção" (QuickEdit) e PAUSA o programa
    até apertar Enter/Esc — o monitor pararia de consultar e de alertar. Aqui isso é desligado."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        entrada = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        modo = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(entrada, ctypes.byref(modo)):
            return False  # não é um console (ex.: entrada redirecionada)
        novo = (modo.value & ~0x0040) | 0x0080  # QuickEdit desligado + ENABLE_EXTENDED_FLAGS ligado
        return bool(kernel32.SetConsoleMode(entrada, novo))
    except Exception:
        return False


def main(argv=None):
    args = _argumentos(argv)
    _ajustar_console()
    if requests is None:
        print("[ERRO] Faltam bibliotecas. Rode Instalar_Dependencias.bat "
              "(ou: py -3 -m pip install -r requirements.txt).")
        return 1
    try:
        cfg = carregar_config(args.arquivo_config)
    except ConfigInvalida as e:
        print(f"[ERRO] config.json: {e}")
        return 1
    configurar_logging(args.debug)

    if args.config:
        configurar_credenciais(cfg)
        if not args.open_browser:
            print("\nConfiguração concluída! Agora é só abrir o Ligar_Monitor.bat.\n"
                  "(Se o Guardião já estava aberto, feche aquela janela e abra de novo para usar os dados novos.)")
            return 0
    token, webhook, analista = obter_credenciais(cfg)

    try:
        import flask  # noqa: F401
    except ImportError:
        print("[ERRO] Falta a biblioteca 'flask'. Rode Instalar_Dependencias.bat.")
        return 1
    if not porta_livre(cfg.get("host_painel", "127.0.0.1"), cfg["porta"]):
        print(f"[ERRO] A porta {cfg['porta']} já está em uso. O Guardião já está aberto em outra janela? "
              f"Feche-o (ou mude 'porta' no config.json).")
        return 1

    desativar_selecao_do_console()  # só agora: durante a digitação das credenciais o clique direito cola

    estado = Estado(cfg)
    estado.atualizar_metricas(analista=analista)
    historico = Historico(ARQUIVO_HISTORICO)
    classificador = Classificador(cfg["termos_produto"], cfg["grupos"], cfg.get("termos_exclusao_produto"))
    diagnostico = Diagnostico(ARQUIVO_DIAGNOSTICO) if (args.diagnostico or cfg["diagnostico"]) else None

    res = validar_webhook(webhook)
    if res.ok:
        log.info("Webhook do Discord validado.")
        if cfg["discord_mensagem_inicio"]:
            enviar_discord(webhook, {"username": "Guardião Protheus",
                                     "content": f"✅ **Guardião Protheus v{VERSAO} online!** (Analista: **{analista}**)"})
    elif res.permanente:
        log.error("Discord: %s. Rode Trocar_Credenciais.bat.", res.detalhe)
    else:
        log.warning("Não consegui validar o webhook agora (%s); seguindo mesmo assim.", res.detalhe)
    log.info("Discord no modo '%s'%s.", cfg["discord_detalhe"],
             " (inclui cliente, solicitante e trecho do relato; use 'reduzido' no config.json para enviar menos)"
             if cfg["discord_detalhe"] == "completo" else "")
    if diagnostico:
        log.info("Modo diagnóstico ativo: gravando %s", os.path.basename(ARQUIVO_DIAGNOSTICO))

    fila = MonitorFila(cfg, ClienteMovidesk(cfg, token), webhook, estado, classificador, historico,
                       diagnostico=diagnostico, webhook_invalido=res.permanente)
    placar = MonitorMetricas(cfg, ClienteMovidesk(cfg, token), analista, estado)
    backlog_niveis = MonitorBacklogNiveis(cfg, ClienteMovidesk(cfg, token), estado)
    if res.permanente:
        fila._atualizar_aviso_discord()
    parar = threading.Event()
    threading.Thread(target=executar_em_loop, args=("fila", fila.executar_ciclo, parar), daemon=True).start()
    threading.Thread(target=executar_em_loop, args=("placar", placar.executar_ciclo, parar), daemon=True).start()
    threading.Thread(target=executar_em_loop, args=("backlog_niveis", backlog_niveis.executar_ciclo, parar), daemon=True).start()

    app = criar_app(estado, cfg=cfg)
    try:  # tira o banner do Flask ("Serving Flask app...") para o console mostrar só o que importa
        import flask.cli
        flask.cli.show_server_banner = lambda *args, **kwargs: None
    except Exception:
        pass
    host_exib = cfg.get("host_painel", "127.0.0.1")
    url_host = "127.0.0.1" if host_exib == "0.0.0.0" else host_exib
    url = f"http://{url_host}:{cfg['porta']}"
    if args.open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    log.info("GUARDIÃO PROTHEUS v%s NO AR! Painel local: %s (Ctrl+C para encerrar)", VERSAO, url)
    try:
        app.run(host=cfg.get("host_painel", "127.0.0.1"), port=cfg["porta"], threaded=True, use_reloader=False)
    except KeyboardInterrupt:
        pass
    parar.set()
    log.info("Guardião encerrado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
