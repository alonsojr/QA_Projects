# -*- coding: utf-8 -*-
"""Testes automáticos do Guardião Protheus.

Rodar (na pasta do monitor.py):
    py -3 -m unittest discover -s testes -v

Nada aqui acessa o Movidesk ou o Discord de verdade: usamos servidores falsos em 127.0.0.1
e respostas roteirizadas. Os dados dos tickets são inventados.
"""
import contextlib
import io
import json
import logging
import os
import re
import socket
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import requests  # noqa: E402

import monitor as m  # noqa: E402

try:
    import flask  # noqa: F401
    TEM_FLASK = True
except ImportError:  # pragma: no cover
    TEM_FLASK = False


# ----------------------------------------------------------------------------- apoios
def cfg_padrao(**mudancas):
    cfg = m.carregar_config("/nao/existe.json")
    cfg.update(mudancas)
    return cfg


class RespFalsa:
    def __init__(self, status=200, corpo=None, cabecalhos=None, texto=None):
        self.status_code = status
        self._corpo = corpo
        self.headers = cabecalhos or {}
        self.text = texto if texto is not None else (json.dumps(corpo) if corpo is not None else "")

    def json(self):
        if self._corpo is None:
            raise ValueError("sem corpo")
        return self._corpo


class ClienteFalso:
    """Devolve respostas roteirizadas (a última se repete) e guarda os parâmetros recebidos."""

    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.chamadas = []

    def get_tickets(self, params, timeout=20):
        self.chamadas.append(dict(params))
        r = self.respostas.pop(0) if len(self.respostas) > 1 else self.respostas[0]
        if isinstance(r, Exception):
            raise r
        return r


def ticket_bruto(i, assunto="Protheus fora do ar", tipo=2, owner=None, desc="Ambiente indisponivel",
                 criado="2026-12-10T18:00:00.00", servico="Protheus", categoria="Infra"):
    return {"id": i, "type": tipo, "owner": owner, "subject": assunto, "category": categoria,
            "urgency": "Alta", "serviceFirstLevel": servico, "serviceSecondLevel": None,
            "serviceThirdLevel": None, "createdDate": criado, "status": "Novo",
            "clients": [{"businessName": "Cliente X"}], "createdBy": {"businessName": "Fulano"},
            "actions": [{"description": desc}]}


def criar_servidor(rotas):
    """Servidor HTTP falso. rotas: {(METODO, caminho): [(status, corpo, cabecalhos), ...]} (a última repete)."""
    class H(BaseHTTPRequestHandler):
        def _responder(self):
            n = int(self.headers.get("Content-Length", 0))
            corpo = self.rfile.read(n) if n else b""
            partes = urlsplit(self.path)
            self.server.recebidos.append(
                {"metodo": self.command, "caminho": partes.path, "query": parse_qs(partes.query),
                 "cabecalhos": dict(self.headers), "corpo": corpo})
            fila = rotas[(self.command, partes.path)]
            status, dados, cab = fila.pop(0) if len(fila) > 1 else fila[0]
            texto = json.dumps(dados).encode() if dados is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(texto)))
            for k, v in (cab or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(texto)

        do_GET = do_POST = _responder

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    srv.recebidos = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def porta_fechada():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    porta = s.getsockname()[1]
    s.close()
    return porta


class BaseTeste(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)

    def servidor(self, rotas):
        srv = criar_servidor(rotas)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# ----------------------------------------------------------------------------- texto e datas
class TestTextoEDatas(unittest.TestCase):
    def test_normalizar_texto(self):
        self.assertEqual(m.normalizar_texto("Após — Ação!  <b>S-2200</b>"), "apos acao s 2200")
        self.assertEqual(m.normalizar_texto(None), "")

    def test_datas_utc_para_brasilia(self):
        for iso in ("2026-12-10T18:00:00.00", "2026-12-10T18:00:00.1234567", "2026-12-10T18:00:00Z",
                    "2026-12-10T18:00:00+00:00", "2026-12-10T15:00:00-03:00"):
            dt = m.converter_iso_para_brasilia(iso)
            self.assertEqual(dt.strftime("%d/%m/%Y %H:%M"), "10/12/2026 15:00", iso)
        self.assertIsNone(m.converter_iso_para_brasilia("lixo"))
        self.assertIsNone(m.converter_iso_para_brasilia("2026-13-45T00:00:00"))
        self.assertEqual(m.formatar_data_brasil("2026-12-10T18:00:00"), "10/12/2026 às 15:00")
        self.assertEqual(m.formatar_data_brasil(None), "Não informada")

    def test_texto_seguro_troca_caracteres_invalidos(self):
        self.assertEqual(m._texto("a\ud83db"), "a?b")          # emoji cortado ao meio (surrogate solto)
        self.assertEqual(m._texto(None, "x"), "x")
        self.assertEqual(m._texto(123), "123")
        self.assertEqual(m._texto("   ", "vazio"), "vazio")

    def test_so_tags_de_verdade_sao_removidas(self):
        self.assertEqual(m.normalizar_texto("<p>Oi <b>mundo</b><!-- x --><br/></p>"), "oi mundo")
        # um "<" solto NÃO pode apagar o trecho até o próximo ">"
        self.assertIn("protheus fora do ar", m.normalizar_texto("se a < b e Protheus fora do ar e c > d"))
        self.assertEqual(m.limpar_html("a <i>b</i> &amp; c"), "a b & c")

    def test_urgencia(self):
        self.assertEqual(m.nivel_urgencia("Urgente"), "alta")
        self.assertEqual(m.nivel_urgencia("Normal"), "media")
        self.assertEqual(m.nivel_urgencia("Baixa"), "baixa")
        self.assertEqual(m.nivel_urgencia(None), "nd")
        self.assertTrue(m.formatar_urgencia("Alta").startswith("🔴"))


# ----------------------------------------------------------------------------- filtro
class TestClassificador(unittest.TestCase):
    def setUp(self):
        cfg = cfg_padrao()
        self.c = m.Classificador(cfg["termos_produto"], cfg["grupos"])

    def r(self, texto):
        return self.c.classificar(m.normalizar_texto(texto))

    def test_casos_legitimos_alertam(self):
        for texto in ("Protheus fora do ar, ambiente indisponivel",
                      "No Protheus o espelho de ponto retorna erro",
                      "Protheus error log: variable does not exist",
                      "Os servidores do Protheus estao lentos",
                      "Falha ao aplicar patches do RPO no Protheus",
                      "Protheus: APO corrompido",
                      "TOTVS - problema de certificado digital",
                      "SIGAPON: batida de ponto nao integra"):
            self.assertTrue(self.r(texto).relevante, texto)

    def test_falsos_positivos_do_v2_nao_alertam(self):
        for texto in ("Protheus duvida de NF. Após emitir a nota o campo fica vazio. https://prnt.sc/abc",
                      "Protheus: preciso do relatório corporativo de comissões",
                      "Protheus: pedido aparece como block por crédito",
                      "Protheus: Após a última atualização não consigo lançar o pedido",
                      "Protheus: apoio na emissão do apontamento",
                      "Protheus: como cadastrar um produto novo?"):
            c = self.r(texto)
            self.assertFalse(c.relevante, f"{texto} -> {c.termos}")

    def test_exige_o_produto(self):
        c = self.r("Meu RH nao abre, tela branca")
        self.assertFalse(c.relevante)
        self.assertEqual(c.motivo, "sem_produto")
        self.assertEqual(self.r("Protheus: como cadastrar um produto novo?").motivo, "sem_termo_tecnico")

    def test_grupos_e_termos_sao_informados(self):
        c = self.r("Protheus fora do ar e espelho de ponto com erro")
        nomes = [g["nome"] for g in c.grupos]
        self.assertEqual(nomes[0], "Queda / Rede / Banco")  # ordem = prioridade da config
        self.assertIn("Ponto Eletrônico", nomes)
        self.assertIn("fora do ar", c.termos)

    def test_siglas_curtas_so_casam_sozinhas(self):
        rx = m.compilar_termos(["apo", "rpo", "patch"])
        for ok in ("apo corrompido", "o rpo", "aplicar patches", "patch"):
            self.assertIsNotNone(rx.search(ok), ok)
        for ruim in ("apos", "apoio", "corporativo", "rpos", "patchwork"):
            self.assertIsNone(rx.search(ruim), ruim)

    def test_termos_com_acento_ou_hifen_na_config_funcionam(self):
        rx = m.compilar_termos(["indisponível", "e-social", "s-2200"])
        self.assertIsNotNone(rx.search(m.normalizar_texto("INDISPONIVEL")))
        self.assertIsNotNone(rx.search(m.normalizar_texto("evento S-2200 do e-Social")))

    def test_ruidos_conhecidos_fora_da_lista_padrao(self):
        todos = {m.normalizar_texto(t) for g in cfg_padrao()["grupos"] for t in g["termos"]}
        self.assertNotIn("https", todos)  # casaria com qualquer link

    def test_nomes_de_ambiente_com_numero_colado(self):
        for texto in ("Protheus12 fora do ar", "TOTVS12 sem acesso", "Protheus: appserver01 parado",
                      "Protheus travou", "Protheus parou de funcionar"):
            self.assertTrue(self.r(texto).relevante, texto)

    def test_sinal_de_menor_solto_nao_apaga_o_texto(self):
        self.assertTrue(self.r("se a < b e Protheus fora do ar e c > d").relevante)


# ----------------------------------------------------------------------------- config
class TestConfig(BaseTeste):
    def test_arquivo_enviado_e_igual_ao_padrao_do_codigo(self):
        self.assertEqual(m.carregar_config(os.path.join(RAIZ, "config.json")), cfg_padrao())

    def gravar(self, texto, codificacao="utf-8"):
        caminho = os.path.join(self.tmp, "c.json")
        with open(caminho, "wb") as f:
            f.write(texto.encode(codificacao))
        return caminho

    def test_json_quebrado_da_mensagem_amigavel(self):
        with self.assertRaises(m.ConfigInvalida) as ctx:
            m.carregar_config(self.gravar('{"porta": 5000 "x": 1}'))
        self.assertIn("linha 1", str(ctx.exception))

    def test_valores_invalidos(self):
        casos = ['{"porta": 80}', '{"porta": "5000"}', '{"intervalo_fila_segundos": 5}',
                 '{"sla_amarelo_minutos": 40, "sla_vermelho_minutos": 30}', '{"discord_detalhe": "tudo"}',
                 '{"autenticacao": "x"}', '{"termos_produto": []}', '{"grupos": [{"nome": "A"}]}',
                 '{"grupos": [{"nome": "A", "cor": "vermelho", "termos": ["x"]}]}',
                 '{"api_url": "ftp://x"}', '{"diagnostico": "sim"}', '[1, 2]',
                 '{"pausa_entre_paginas_segundos": 0}']
        for texto in casos:
            with self.assertRaises(m.ConfigInvalida, msg=texto):
                m.carregar_config(self.gravar(texto))

    def test_comentarios_e_chaves_desconhecidas(self):
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            cfg = m.carregar_config(self.gravar('{"_ajuda": "oi", "porta": 5050, "naoexiste": 1}'))
        self.assertEqual(cfg["porta"], 5050)
        self.assertIn("naoexiste", saida.getvalue())

    def test_aceita_arquivo_salvo_como_ansi_e_com_bom(self):
        texto = '{"grupos": [{"nome": "Ponto", "termos": ["férias", "benefício"]}]}'
        cfg = m.carregar_config(self.gravar(texto, "cp1252"))
        self.assertEqual(cfg["grupos"][0]["termos"], ["férias", "benefício"])
        cfg = m.carregar_config(self.gravar("﻿" + texto, "utf-8"))
        self.assertEqual(cfg["grupos"][0]["nome"], "Ponto")

    def test_cor_padrao_por_posicao(self):
        cfg = m.carregar_config(self.gravar('{"grupos": [{"nome": "A", "termos": ["x"]}]}'))
        self.assertEqual(cfg["grupos"][0]["cor"], m.PALETA[0])


# ----------------------------------------------------------------------------- histórico
class TestHistorico(BaseTeste):
    def arq(self, conteudo=None):
        caminho = os.path.join(self.tmp, "h.json")
        if conteudo is not None:
            with open(caminho, "w", encoding="utf-8") as f:
                f.write(conteudo)
        return caminho

    def test_sem_arquivo_e_primeira_carga(self):
        self.assertTrue(m.Historico(self.arq()).primeira_carga)

    def test_lista_vazia_do_v2_conta_como_sem_historico(self):
        h = m.Historico(self.arq("[]"))
        self.assertTrue(h.primeira_carga)
        self.assertEqual(h.ids, set())

    def test_lista_do_v2_com_ids_e_aproveitada(self):
        h = m.Historico(self.arq("[10, 20, 30]"))
        self.assertFalse(h.primeira_carga)
        self.assertEqual(h.ids, {10, 20, 30})

    def test_formato_novo_vazio_nao_e_primeira_carga(self):
        h = m.Historico(self.arq('{"versao": 3, "ids": []}'))
        self.assertFalse(h.primeira_carga)

    def test_arquivo_vazio_e_marcador_nao_e_erro(self):
        for vazio in ("", "   \n"):
            h = m.Historico(self.arq(vazio))
            self.assertTrue(h.primeira_carga)
            self.assertEqual(h.aviso, "")

    def test_arquivo_ilegivel_nunca_silencia_alertas(self):
        # antes: virava "primeira carga" e os alertas do período desligado se perdiam sem aviso
        for lixo in ("{nao e json", '"texto"', "42", '{"ids": "x"}'):
            with self.subTest(lixo=lixo), self.assertLogs("guardiao", level="WARNING"):
                h = m.Historico(self.arq(lixo))
                self.assertFalse(h.primeira_carga)
                self.assertEqual(h.ids, set())
                self.assertIn("ilegível", h.aviso)

    def test_aceita_bom_do_bloco_de_notas(self):
        h = m.Historico(self.arq("\ufeff[10, 20]"))
        self.assertEqual((h.ids, h.primeira_carga), ({10, 20}, False))

    def test_fica_sujo_ate_gravar(self):
        h = m.Historico(self.arq())
        self.assertFalse(h.sujo)
        h.adicionar(1)
        self.assertTrue(h.sujo)
        self.assertTrue(h.salvar())
        self.assertFalse(h.sujo)

    def test_salvar_e_recarregar_sem_deixar_temporario(self):
        caminho = self.arq()
        h = m.Historico(caminho)
        for i in (5, 6, 7):
            h.adicionar(i)
        self.assertTrue(h.salvar())
        self.assertFalse(os.path.exists(caminho + ".tmp"))
        h2 = m.Historico(caminho)
        self.assertEqual((h2.ids, h2.primeira_carga), ({5, 6, 7}, False))

    def test_guarda_so_os_500_maiores_ids(self):
        caminho = self.arq()
        h = m.Historico(caminho)
        for i in range(1, 701):
            h.adicionar(i)
        h.salvar()
        with open(caminho, encoding="utf-8") as f:
            ids = json.load(f)["ids"]
        self.assertEqual((len(ids), ids[0], ids[-1]), (500, 201, 700))


# ----------------------------------------------------------------------------- segredos e logs
class TestSegredos(BaseTeste):
    def test_redigir_padroes(self):
        s = m.redigir("GET /public/v1/tickets?token=abc-123&$top=1 e /api/webhooks/123456/SEGREDOWEB e Bearer tok.en-9")
        for vazado in ("abc-123", "SEGREDOWEB", "tok.en-9"):
            self.assertNotIn(vazado, s)
        self.assertIn("$top=1", s)

    def test_redigir_valores_registrados(self):
        m.registrar_segredo("https://discord.com/api/webhooks/777/ULTRASECRETO99")
        m.registrar_segredo("TOKEN-REGISTRADO-XYZ")
        s = m.redigir("falha em https://discord.com/api/webhooks/777/ULTRASECRETO99 usando TOKEN-REGISTRADO-XYZ ULTRASECRETO99")
        for vazado in ("ULTRASECRETO99", "TOKEN-REGISTRADO-XYZ"):
            self.assertNotIn(vazado, s)

    def test_formatador_mascara_mensagem_e_traceback(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(m.FormatadorSeguro("%(message)s"))
        lg = logging.getLogger("teste.segredos")
        lg.addHandler(h)
        lg.propagate = False
        self.addCleanup(lg.removeHandler, h)
        try:
            raise RuntimeError("falhou em /public/v1/tickets?token=SEGREDO-NO-TRACEBACK&x=1")
        except RuntimeError:
            lg.exception("erro com token=SEGREDO-NA-MENSAGEM")
        saida = buf.getvalue()
        self.assertNotIn("SEGREDO-NO-TRACEBACK", saida)
        self.assertNotIn("SEGREDO-NA-MENSAGEM", saida)
        self.assertIn("Traceback", saida)

    def test_descrever_erro_nao_traz_url_nem_token(self):
        porta = porta_fechada()
        with self.assertRaises(requests.exceptions.RequestException) as ctx:
            requests.get(f"http://127.0.0.1:{porta}/public/v1/tickets", params={"token": "TOKEN-SECRETO"}, timeout=2)
        texto = m.descrever_erro(ctx.exception)
        self.assertNotIn("TOKEN-SECRETO", texto)
        self.assertNotIn("127.0.0.1", texto)
        self.assertEqual(texto, "sem conexão com o servidor")

    def test_retry_after(self):
        self.assertEqual(m.segundos_retry_after(RespFalsa(429, {}, {"Retry-After": "7"})), 7.0)
        self.assertEqual(m.segundos_retry_after(RespFalsa(429, {"retry_after": 1.5})), 1.5)
        self.assertEqual(m.segundos_retry_after(RespFalsa(429, {"retry_after": 2500})), 2.5)  # ms (API antiga)
        self.assertEqual(m.segundos_retry_after(RespFalsa(429, {}), padrao=60.0), 60.0)
        self.assertEqual(m.segundos_retry_after(RespFalsa(429, {}, {"Retry-After": "99999"})), 900.0)


# ----------------------------------------------------------------------------- discord
class TestDiscord(BaseTeste):
    def url(self, base, caminho="/api/webhooks/1/SEGREDO123"):
        return base + caminho

    def test_sucesso(self):
        srv, base = self.servidor({("POST", "/api/webhooks/1/SEGREDO123"): [(204, None, None)]})
        r = m.enviar_discord(self.url(base), {"content": "oi"}, dormir=lambda s: None)
        self.assertTrue(r.ok)
        self.assertEqual(json.loads(srv.recebidos[0]["corpo"])["content"], "oi")

    def test_webhook_apagado_e_permanente(self):
        _, base = self.servidor({("POST", "/api/webhooks/1/SEGREDO123"): [(404, {"code": 10015}, None)]})
        r = m.enviar_discord(self.url(base), {"content": "oi"}, dormir=lambda s: None)
        self.assertEqual((r.ok, r.permanente, r.status), (False, True, 404))

    def test_400_e_permanente_para_aquele_pedido(self):
        _, base = self.servidor({("POST", "/api/webhooks/1/SEGREDO123"): [(400, {"embeds": ["x"]}, None)]})
        r = m.enviar_discord(self.url(base), {"content": "oi"}, dormir=lambda s: None)
        self.assertEqual((r.ok, r.permanente, r.status), (False, True, 400))

    def test_429_espera_o_retry_after_e_reenvia(self):
        esperas = []
        srv, base = self.servidor({("POST", "/api/webhooks/1/SEGREDO123"): [
            (429, {"retry_after": 0.5}, {"Retry-After": "1"}), (204, None, None)]})
        r = m.enviar_discord(self.url(base), {"content": "oi"}, dormir=esperas.append)
        self.assertTrue(r.ok)
        self.assertEqual(esperas, [1.0])
        self.assertEqual(len(srv.recebidos), 2)

    def test_429_persistente_nao_e_permanente(self):
        _, base = self.servidor({("POST", "/api/webhooks/1/SEGREDO123"): [(429, {"retry_after": 1}, None)]})
        r = m.enviar_discord(self.url(base), {"content": "oi"}, dormir=lambda s: None)
        self.assertEqual((r.ok, r.permanente, r.status), (False, False, 429))

    def test_500_tenta_de_novo_e_desiste_sem_ser_permanente(self):
        esperas = []
        srv, base = self.servidor({("POST", "/api/webhooks/1/SEGREDO123"): [(500, {}, None)]})
        r = m.enviar_discord(self.url(base), {"content": "oi"}, tentativas=3, dormir=esperas.append)
        self.assertEqual((r.ok, r.permanente, r.status), (False, False, 500))
        self.assertEqual(len(srv.recebidos), 3)
        self.assertEqual(esperas, [2, 4])

    def test_403_e_transitorio_e_nao_vira_webhook_invalido(self):
        esperas = []
        srv, base = self.servidor({("POST", "/api/webhooks/1/SEGREDO123"): [(403, {}, None)]})
        r = m.enviar_discord(self.url(base), {"content": "oi"}, tentativas=2, dormir=esperas.append)
        self.assertEqual((r.ok, r.permanente, r.status), (False, False, 403))
        self.assertEqual((len(srv.recebidos), esperas), (2, [2]))

    def test_sem_conexao_nao_vaza_o_segredo_do_webhook(self):
        url = self.url(f"http://127.0.0.1:{porta_fechada()}")
        r = m.enviar_discord(url, {"content": "oi"}, tentativas=2, dormir=lambda s: None)
        self.assertEqual((r.ok, r.permanente), (False, False))
        self.assertNotIn("SEGREDO123", r.detalhe)

    def test_validar_webhook(self):
        _, base = self.servidor({("GET", "/api/webhooks/1/ok"): [(200, {"id": "1"}, None)],
                                 ("GET", "/api/webhooks/1/apagado"): [(404, {}, None)],
                                 ("GET", "/api/webhooks/1/erro"): [(502, {}, None)],
                                 ("GET", "/api/webhooks/1/proibido"): [(403, {}, None)]})
        self.assertTrue(m.validar_webhook(base + "/api/webhooks/1/ok").ok)
        r = m.validar_webhook(base + "/api/webhooks/1/apagado")
        self.assertEqual((r.ok, r.permanente), (False, True))
        r = m.validar_webhook(base + "/api/webhooks/1/erro")
        self.assertEqual((r.ok, r.permanente), (False, False))
        r = m.validar_webhook(base + "/api/webhooks/1/proibido")   # 403 pode ser bloqueio momentâneo
        self.assertEqual((r.ok, r.permanente), (False, False))
        self.assertFalse(m.validar_webhook(f"http://127.0.0.1:{porta_fechada()}/api/webhooks/1/x").permanente)

    # ---- payloads
    def item(self, **mudancas):
        it = {"id": 123456, "assunto": "Protheus fora do ar", "categoria": "Infra", "servico": "Protheus > Infra",
              "cliente": "Cliente X", "solicitante": "Fulano", "descricao": "Ambiente _fora_ *do* ar",
              "urgencia_fmt": "🔴 Alta", "data_abertura": "10/12/2026 às 15:00",
              "link": "https://x.movidesk.com/Ticket/Edit/123456",
              "grupos": [{"nome": "Queda", "cor": "#ef5350"}], "termos": ["fora do ar"]}
        it.update(mudancas)
        return it

    def test_payload_respeita_limites_do_discord(self):
        p = m.montar_payload_alerta(self.item(assunto="X" * 400, servico="", cliente="", descricao="d" * 900))
        emb = p["embeds"][0]
        self.assertLessEqual(len(emb["title"]), 256)
        self.assertLessEqual(len(emb["description"]), 4096)
        for campo in emb["fields"]:
            self.assertTrue(campo["value"].strip(), campo)
            self.assertLessEqual(len(campo["value"]), 1024)
            self.assertLessEqual(len(campo["name"]), 256)
        self.assertEqual(p["allowed_mentions"], {"parse": []})
        self.assertEqual(emb["color"], 0xEF5350)

    def test_modo_reduzido_nao_envia_dados_do_cliente(self):
        completo = json.dumps(m.montar_payload_alerta(self.item(), "completo"), ensure_ascii=False)
        reduzido = json.dumps(m.montar_payload_alerta(self.item(), "reduzido"), ensure_ascii=False)
        for dado in ("Cliente X", "Fulano", "Relato do cliente", "Ambiente"):
            self.assertIn(dado, completo)
            self.assertNotIn(dado, reduzido)
        for mantido in ("#123456", "Protheus > Infra", "fora do ar", "Ticket/Edit/123456"):
            self.assertIn(mantido, reduzido)

    def test_markdown_do_cliente_nao_quebra_a_formatacao(self):
        p = m.montar_payload_alerta(self.item())
        self.assertIn("\\_fora\\_", p["embeds"][0]["description"])

    def test_texto_do_cliente_nao_vira_link_nem_mencao(self):
        # e-mail de phishing que vira ticket: "[Redefinir senha](http://golpe)" não pode ser clicável no Discord
        p = m.montar_payload_alerta(self.item(
            descricao="[Redefinir senha](http://golpe.example) <@&123> <http://x.example>"))
        desc = p["embeds"][0]["description"]
        self.assertNotIn("](", desc)
        self.assertIn("\\[Redefinir senha\\]\\(http://golpe.example\\)", desc)
        self.assertIn("\\<@&123>", desc)
        self.assertIn("\\<http://x.example>", desc)

    def test_resumo_dividido_em_lotes_que_cabem(self):
        tickets = [self.item(id=i, assunto="A" * 200) for i in range(90)]
        lotes = m.dividir_resumos(tickets)
        self.assertGreater(len(lotes), 1)
        self.assertEqual([t["id"] for lote in lotes for t in lote], list(range(90)))   # nenhum fica de fora
        for lote in lotes:
            self.assertLessEqual(len(m.montar_payload_resumo(lote)["embeds"][0]["description"]), 4096)
        self.assertEqual(m.dividir_resumos([]), [])

    def test_resumo_cabe_no_limite(self):
        tickets = [self.item(id=i, assunto="A" * 200) for i in range(60)]
        p = m.montar_payload_resumo(tickets)
        self.assertLessEqual(len(p["embeds"][0]["description"]), 4096)
        self.assertIn("+60", p["embeds"][0]["title"])


# ----------------------------------------------------------------------------- cliente Movidesk
class TestClienteMovidesk(BaseTeste):
    def test_token_na_url_ou_no_cabecalho(self):
        srv, base = self.servidor({("GET", "/public/v1/tickets"): [(200, [], None)]})
        cfg = cfg_padrao(api_url=base + "/public/v1")
        m.ClienteMovidesk(cfg, "TOKEN123").get_tickets({"$top": 1})
        rec = srv.recebidos[-1]
        self.assertEqual(rec["query"]["token"], ["TOKEN123"])
        self.assertNotIn("Authorization", rec["cabecalhos"])

        cfg["autenticacao"] = "cabecalho"
        m.ClienteMovidesk(cfg, "TOKEN123").get_tickets({"$top": 1})
        rec = srv.recebidos[-1]
        self.assertNotIn("token", rec["query"])
        self.assertEqual(rec["cabecalhos"]["Authorization"], "Bearer TOKEN123")

    def test_testar_token(self):
        srv, base = self.servidor({("GET", "/public/v1/tickets"): [(200, [], None), (401, {}, None), (500, {}, None)]})
        cfg = cfg_padrao(api_url=base + "/public/v1")
        self.assertEqual(m.testar_token(cfg, "t"), (True, "token aceito"))
        ok, msg = m.testar_token(cfg, "t")
        self.assertFalse(ok)
        self.assertIn("recusado", msg)
        ok, msg = m.testar_token(cfg, "t")
        self.assertFalse(ok)
        self.assertIn("500", msg)


# ----------------------------------------------------------------------------- monitor da fila
class TestMonitorFila(BaseTeste):
    def montar(self, respostas, historico=None, discord=None, **cfg_extra):
        self.cfg = cfg_padrao(**cfg_extra)
        self.estado = m.Estado(self.cfg)
        caminho = os.path.join(self.tmp, "historico.json")
        if historico is not None:
            with open(caminho, "w", encoding="utf-8") as f:
                f.write(historico)
        self.historico = m.Historico(caminho)
        self.cliente = ClienteFalso(respostas)
        self.envios = []
        self.resultados = list(discord or [m.ResultadoEnvio(True)])  # a última se repete; dá para trocar no teste

        def falso_enviar(webhook, payload, **kw):
            self.envios.append(payload)
            return self.resultados.pop(0) if len(self.resultados) > 1 else self.resultados[0]

        p = mock.patch.object(m, "enviar_discord", side_effect=falso_enviar)
        p.start()
        self.addCleanup(p.stop)

        # a conferência do webhook (GET) nunca vai à rede; por padrão ele continua "inválido"
        self.revalidacoes = []
        self.resposta_validacao = m.ResultadoEnvio(False, True, 404, "webhook inválido ou removido (HTTP 404)")

        def falsa_validacao(url, **kw):
            self.revalidacoes.append(url)
            return self.resposta_validacao

        p2 = mock.patch.object(m, "validar_webhook", side_effect=falsa_validacao)
        p2.start()
        self.addCleanup(p2.stop)

        self.esperas = []
        self.relogio = [1000.0]  # relógio falso (monotônico): os testes avançam o tempo sem esperar
        self.mon = m.MonitorFila(
            self.cfg, self.cliente, "https://discord.com/api/webhooks/1/x", self.estado,
            m.Classificador(self.cfg["termos_produto"], self.cfg["grupos"]), self.historico,
            dormir=self.esperas.append, relogio=lambda: self.relogio[0])
        return self.mon

    def avancar(self, segundos):
        self.relogio[0] += segundos

    def fila(self, *tickets):
        return RespFalsa(200, list(tickets))

    def titulos(self):
        return [e["embeds"][0]["title"] for e in self.envios]

    def test_primeira_carga_sem_historico_registra_sem_alertar(self):
        mon = self.montar([self.fila(ticket_bruto(101), ticket_bruto(102))])
        self.assertEqual(mon.executar_ciclo(), 30.0)
        self.assertEqual(self.envios, [])
        self.assertEqual(self.historico.ids, {101, 102})
        self.assertEqual(len(self.estado.snapshot()["fila"]), 2)
        self.assertEqual(self.estado.snapshot()["alertas"], [])
        self.assertTrue(m.Historico(self.historico.caminho).ids == {101, 102})

    def test_historico_vazio_do_pacote_nao_gera_rajada(self):
        # o v2 disparava 12 alertas aqui; o arquivo "[]" agora conta como "sem histórico"
        mon = self.montar([self.fila(*[ticket_bruto(i) for i in range(200, 212)])], historico="[]")
        mon.executar_ciclo()
        self.assertEqual(self.envios, [])
        self.assertEqual(len(self.historico.ids), 12)

    def test_ticket_novo_alerta_uma_vez_so(self):
        mon = self.montar([self.fila(ticket_bruto(101)),
                           self.fila(ticket_bruto(102), ticket_bruto(101)),
                           self.fila(ticket_bruto(102), ticket_bruto(101))])
        mon.executar_ciclo()
        mon.executar_ciclo()
        self.assertEqual(len(self.envios), 1)
        self.assertIn("#102", self.titulos()[0])
        mon.executar_ciclo()
        self.assertEqual(len(self.envios), 1)
        snap = self.estado.snapshot()
        self.assertEqual([a["id"] for a in snap["alertas"]], [102])
        self.assertIn(102, m.Historico(self.historico.caminho).ids)

    def test_reiniciar_alerta_o_que_chegou_com_o_monitor_desligado(self):
        mon = self.montar([self.fila(ticket_bruto(101), ticket_bruto(102))], historico='{"versao": 3, "ids": [101]}')
        mon.executar_ciclo()
        self.assertEqual(len(self.envios), 1)
        self.assertIn("#102", self.titulos()[0])

    def test_falha_transitoria_do_discord_nao_marca_como_alertado(self):
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101))],
                          discord=[m.ResultadoEnvio(False, False, 500, "erro no servidor do Discord (HTTP 500)"),
                                   m.ResultadoEnvio(True)])
        mon.executar_ciclo()  # baseline
        mon.executar_ciclo()  # 1ª tentativa falha -> espera 30 s antes de insistir
        self.assertNotIn(102, self.historico.ids)
        self.assertIn("instável", " ".join(self.estado.snapshot()["avisos"]))
        mon.executar_ciclo()  # ainda dentro da espera: não tenta de novo
        self.assertEqual(len(self.envios), 1)
        self.avancar(31)
        mon.executar_ciclo()  # agora tenta e consegue
        self.assertEqual(len(self.envios), 2)
        self.assertIn(102, self.historico.ids)
        self.assertEqual(self.estado.snapshot()["avisos"], [])
        self.assertEqual([a["id"] for a in self.estado.snapshot()["alertas"]], [102])  # painel avisou 1x

    def test_webhook_invalido_para_de_enviar_mas_o_painel_continua_avisando(self):
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101)),
                           self.fila(ticket_bruto(103), ticket_bruto(102), ticket_bruto(101))],
                          discord=[m.ResultadoEnvio(False, True, 404, "webhook inválido ou removido (HTTP 404)")])
        mon.executar_ciclo()
        mon.executar_ciclo()
        mon.executar_ciclo()
        self.assertEqual(len(self.envios), 1)  # só a 1ª tentativa; depois nem tenta
        self.assertTrue(mon.webhook_invalido)
        self.assertNotIn(102, self.historico.ids)  # fica para alertar depois que o webhook for corrigido
        self.assertIn("webhook inválido", " ".join(self.estado.snapshot()["avisos"]))
        self.assertEqual([a["id"] for a in self.estado.snapshot()["alertas"]], [102, 103])

    def test_400_desiste_so_daquele_ticket(self):
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101)),
                           self.fila(ticket_bruto(103), ticket_bruto(102), ticket_bruto(101))],
                          discord=[m.ResultadoEnvio(False, True, 400, "o Discord recusou a mensagem (HTTP 400)"),
                                   m.ResultadoEnvio(True)])
        for _ in range(3):
            mon.executar_ciclo()
        self.assertEqual(len(self.envios), 2)  # 102 recusado uma vez e abandonado; 103 enviado
        self.assertFalse(mon.webhook_invalido)
        self.assertEqual(self.historico.ids, {101, 103})
        self.assertIn("1 alerta(s) recusado(s)", " ".join(self.estado.snapshot()["avisos"]))

    def test_discord_fora_por_horas_nunca_desiste_e_entrega_na_volta(self):
        # antes: depois de 10 ciclos (~6 min) o ticket era abandonado e o alerta se perdia até reiniciar
        falha = m.ResultadoEnvio(False, False, None, "tempo esgotado")
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101))],
                          discord=[falha])
        mon.executar_ciclo()  # baseline
        for _ in range(240):  # 2 horas de ciclos de 30 s com o Discord fora do ar
            mon.executar_ciclo()
            self.avancar(30)
        self.assertNotIn(102, mon.desistidos)
        self.assertNotIn(102, self.historico.ids)
        self.assertLess(len(self.envios), 40)  # o disjuntor espaça as tentativas: não martela o Discord
        self.resultados[:] = [m.ResultadoEnvio(True)]  # o Discord volta
        for _ in range(12):  # a próxima tentativa acontece em no máximo 5 min
            mon.executar_ciclo()
            self.avancar(30)
            if 102 in self.historico.ids:
                break
        self.assertIn(102, self.historico.ids)
        self.assertEqual(self.estado.snapshot()["avisos"], [])

    def test_falha_transitoria_nao_trava_nem_insiste_em_todos_os_tickets(self):
        falha = m.ResultadoEnvio(False, False, None, "tempo esgotado")
        novos = [ticket_bruto(i) for i in range(111, 100, -1)]  # 11 tickets novos de uma vez
        mon = self.montar([self.fila(ticket_bruto(1)), self.fila(*novos, ticket_bruto(1))], discord=[falha])
        mon.executar_ciclo()  # baseline
        mon.executar_ciclo()
        self.assertEqual(len(self.envios), 1)  # 1 tentativa só (sem resumo): antes eram 11 x 3 envios
        self.assertEqual(len(self.estado.snapshot()["fila"]), 12)  # e o painel já está com a fila nova
        self.assertEqual(self.historico.ids, {1})

    def test_painel_e_atualizado_antes_de_falar_com_o_discord(self):
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101))])
        vistos = []
        mock_discord = m.enviar_discord

        def espiao(webhook, payload, **kw):
            snap = self.estado.snapshot()
            vistos.append(([t["id"] for t in snap["fila"]], [a["id"] for a in snap["alertas"]]))
            return mock_discord(webhook, payload, **kw)

        with mock.patch.object(m, "enviar_discord", side_effect=espiao):
            mon.executar_ciclo()
            mon.executar_ciclo()
        self.assertEqual(vistos, [([102, 101], [102])])

    def test_webhook_invalido_e_conferido_de_novo_e_retoma_sozinho(self):
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101))],
                          discord=[m.ResultadoEnvio(False, True, 404, "webhook inválido ou removido (HTTP 404)")])
        mon.executar_ciclo()  # baseline
        mon.executar_ciclo()  # 404 -> marcado como inválido
        self.assertTrue(mon.webhook_invalido)
        self.avancar(300)
        mon.executar_ciclo()  # ainda antes de 10 min: nem confere
        self.assertEqual(self.revalidacoes, [])
        self.avancar(301)
        mon.executar_ciclo()  # passou de 10 min: confere (GET) e segue inválido
        self.assertEqual(len(self.revalidacoes), 1)
        self.assertTrue(mon.webhook_invalido)
        self.resposta_validacao = m.ResultadoEnvio(True, False, 200, "")  # o webhook voltou
        self.resultados[:] = [m.ResultadoEnvio(True)]
        self.avancar(601)
        mon.executar_ciclo()
        self.assertFalse(mon.webhook_invalido)
        self.assertIn(102, self.historico.ids)  # o alerta que estava pendente foi entregue
        self.assertEqual(self.estado.snapshot()["avisos"], [])

    def test_403_do_discord_nao_invalida_o_webhook(self):
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101))],
                          discord=[m.ResultadoEnvio(False, False, 403, "acesso negado pelo Discord (HTTP 403)"),
                                   m.ResultadoEnvio(True)])
        mon.executar_ciclo()
        mon.executar_ciclo()
        self.assertFalse(mon.webhook_invalido)
        self.avancar(31)
        mon.executar_ciclo()
        self.assertIn(102, self.historico.ids)

    def test_resumo_grande_vira_varias_mensagens_e_nenhum_ticket_fica_de_fora(self):
        assunto = "Protheus fora do ar no ambiente de producao " + "x" * 40
        ids = list(range(200, 140, -1))  # 60 tickets novos de uma vez
        mon = self.montar([self.fila(ticket_bruto(1)), self.fila(*[ticket_bruto(i, assunto=assunto) for i in ids])],
                          max_alertas_por_ciclo=3)
        mon.executar_ciclo()
        mon.executar_ciclo()
        resumos = [e["embeds"][0]["description"] for e in self.envios if "resumo" in e["embeds"][0]["title"]]
        self.assertGreaterEqual(len(resumos), 2)
        self.assertTrue(all(len(r) <= 4096 for r in resumos))
        listados = re.findall(r"\[#(\d+)\]", "\n".join(resumos))
        self.assertEqual(sorted(map(int, listados)), sorted(ids[3:]))  # 57 no resumo: sem perder nem repetir
        self.assertEqual(self.historico.ids, {1, *ids})

    def test_consulta_simplificada_avisa_e_volta_ao_formato_completo_depois(self):
        mon = self.montar([RespFalsa(400, {}), RespFalsa(400, {}), self.fila(ticket_bruto(1))])
        mon.executar_ciclo()
        mon.executar_ciclo()  # 400 + 400: desceu para o degrau sem 'actions' (sem o relato do cliente)
        mon.executar_ciclo()
        self.assertIn("Consulta simplificada", " ".join(self.estado.snapshot()["avisos"]))
        mon.executar_ciclo()
        self.assertNotIn("actions", self.cliente.chamadas[-1]["$expand"])  # segue simples enquanto não passa o tempo
        self.avancar(1801)
        mon.executar_ciclo()  # agora a API aceita o formato completo de novo
        self.assertIn("$top=1", self.cliente.chamadas[-1]["$expand"])
        self.assertEqual(self.estado.snapshot()["avisos"], [])

    def test_ticket_com_formato_estranho_nao_silencia_a_fila(self):
        esquisito = ticket_bruto(7)
        esquisito.update({"createdBy": "texto", "clients": {"businessName": "x"}, "serviceFirstLevel": 12345,
                          "urgency": 3, "actions": "nada"})
        cortado = ticket_bruto(8, assunto="Protheus \ud83d fora do ar")  # emoji cortado ao meio
        explode = ticket_bruto(10, assunto="BOOM Protheus fora do ar")
        mon = self.montar([self.fila(esquisito, cortado, explode, ticket_bruto(9))])
        mon.diagnostico = m.Diagnostico(os.path.join(self.tmp, "d.csv"))
        original = mon.classificador.classificar

        def classificar(texto):
            if "boom" in texto:
                raise RuntimeError("bug no classificador")
            return original(texto)

        mon.classificador.classificar = classificar
        with self.assertLogs("guardiao", level="ERROR"):
            self.assertEqual(mon.executar_ciclo(), 30.0)
        snap = self.estado.snapshot()
        self.assertEqual(sorted(t["id"] for t in snap["fila"]), [7, 8, 9])  # o 10 é ignorado; os outros seguem
        json.dumps(snap, ensure_ascii=False).encode("utf-8")  # o painel consegue serializar (sem surrogate)
        self.assertNotIn("\ud83d", [t["assunto"] for t in snap["fila"]][1])
        self.assertTrue(snap["status_ok"])

    def test_fila_no_limite_avisa_que_pode_haver_tickets_fora_da_janela(self):
        tickets = [ticket_bruto(i) for i in range(1000, 950, -1)]  # 50 = tamanho_fila
        mon = self.montar([self.fila(*tickets)])
        mon.executar_ciclo()
        self.assertIn("tamanho_fila", " ".join(self.estado.snapshot()["avisos"]))
        self.cliente.respostas = [self.fila(*tickets[:49])]
        mon.executar_ciclo()
        self.assertEqual(self.estado.snapshot()["avisos"], [])

    def test_falha_ao_gravar_o_historico_e_repetida_no_proximo_ciclo(self):
        mon = self.montar([self.fila(ticket_bruto(101)), self.fila(ticket_bruto(102), ticket_bruto(101))])
        mon.executar_ciclo()  # baseline (grava normalmente)
        real, chamadas = os.replace, []

        def replace_que_falha_uma_vez(origem, destino):
            chamadas.append(1)
            if len(chamadas) == 1:
                raise OSError(13, "arquivo em uso")
            return real(origem, destino)

        with mock.patch.object(os, "replace", replace_que_falha_uma_vez), \
                self.assertLogs("guardiao", level="WARNING"):
            mon.executar_ciclo()  # envia o alerta; a gravação falha
            self.assertTrue(self.historico.sujo)
            self.assertNotIn(102, m.Historico(self.historico.caminho).ids)
            mon.executar_ciclo()  # sem novidade na fila, mas tenta gravar de novo
        self.assertFalse(self.historico.sujo)
        self.assertIn(102, m.Historico(self.historico.caminho).ids)

    def test_historico_ilegivel_avisa_no_painel_e_nao_silencia_alertas(self):
        with self.assertLogs("guardiao", level="WARNING"):
            mon = self.montar([self.fila(ticket_bruto(101))], historico="{quebrado")
        mon.executar_ciclo()
        self.assertEqual(len(self.envios), 1)  # em vez de registrar em silêncio, avisa do ticket
        self.assertIn("histórico", " ".join(self.estado.snapshot()["avisos"]).lower())

    def test_espera_entre_falhas_nao_estoura_com_milhares_de_falhas(self):
        mon = self.montar([self.fila()])
        mon.falhas_consecutivas = 5000  # antes: 2 ** 5000 estourava o float (OverflowError)
        self.assertEqual(mon._falha("x", 30.0), 300.0)

    def test_limite_por_ciclo_vira_resumo(self):
        mon = self.montar([self.fila(ticket_bruto(1)), self.fila(*[ticket_bruto(i) for i in range(8, 0, -1)])],
                          max_alertas_por_ciclo=3)
        mon.executar_ciclo()
        mon.executar_ciclo()
        self.assertEqual(len(self.envios), 4)  # 3 individuais (8, 7, 6) + 1 resumo (5, 4, 3, 2)
        self.assertEqual([t.split(" — ")[0] for t in self.titulos()[:3]], ["🎫 Ticket #8", "🎫 Ticket #7", "🎫 Ticket #6"])
        self.assertIn("+4", self.titulos()[3])
        self.assertEqual(self.historico.ids, set(range(1, 9)))

    def test_filtra_tickets_que_nao_interessam(self):
        mon = self.montar([self.fila(
            ticket_bruto(1, tipo=1),                                     # interno
            ticket_bruto(2, owner={"businessName": "Alguém"}),           # já tem responsável
            ticket_bruto(3, assunto="Cadastro de produto", desc="Como cadastrar?"),  # sem termo técnico
            ticket_bruto(4, assunto="Sistema fora do ar", desc="mas nao cita o produto",
                         servico="ERP", categoria="Suporte"),            # sem produto
            ticket_bruto(5),
            {"id": "x", "type": 2, "owner": None},                       # id inválido
            "lixo")])
        mon.executar_ciclo()
        snap = self.estado.snapshot()
        self.assertEqual([t["id"] for t in snap["fila"]], [5])
        motivos = {t["id"]: t["motivo"] for t in snap["descartados"]}
        self.assertEqual(set(motivos), {3, 4})
        self.assertIn("termo técnico", motivos[3])
        self.assertIn("produto", motivos[4])

    def test_campos_publicos_do_painel(self):
        mon = self.montar([self.fila(ticket_bruto(5, criado="2026-12-10T18:00:00"))])
        mon.executar_ciclo()
        t = self.estado.snapshot(agora=datetime(2026, 12, 10, 18, 25, tzinfo=timezone.utc).timestamp())["fila"][0]
        self.assertEqual(t["idade_min"], 25)
        self.assertEqual(t["data_abertura"], "10/12/2026 às 15:00")
        self.assertEqual(t["link"], "https://amstbc.movidesk.com/Ticket/Edit/5")
        self.assertNotIn("descricao", t)  # o relato do cliente não vai para o painel
        self.assertEqual(t["grupos"][0]["nome"], "Queda / Rede / Banco")

    def test_descartados_levam_a_urgencia_para_o_painel(self):
        mon = self.montar([self.fila(ticket_bruto(3, assunto="Cadastro de produto", desc="Como cadastrar?"))])
        mon.executar_ciclo()
        d = self.estado.snapshot()["descartados"][0]
        self.assertEqual((d["urgencia"], d["urgencia_nivel"]), ("Alta", "alta"))
        self.assertNotIn("descricao", d)

    def test_status_e_backoff_exponencial_em_falhas_de_rede(self):
        erro = requests.exceptions.ConnectionError("x /public/v1/tickets?token=SEGREDO-NA-EXCECAO")
        mon = self.montar([erro])
        self.assertEqual([mon.executar_ciclo() for _ in range(6)], [30, 60, 120, 240, 300, 300])
        snap = self.estado.snapshot()
        self.assertFalse(snap["status_ok"])
        self.assertNotIn("SEGREDO-NA-EXCECAO", snap["status"])
        self.cliente.respostas = [self.fila(ticket_bruto(1))]
        self.assertEqual(mon.executar_ciclo(), 30)  # recuperou: volta ao ritmo normal
        self.assertTrue(self.estado.snapshot()["status_ok"])

    def test_excecao_inesperada_vira_status_sem_vazar(self):
        mon = self.montar([RuntimeError("quebrou com token=SEGREDO-INESPERADO")])
        with self.assertLogs("guardiao", level="ERROR"):
            self.assertEqual(mon.executar_ciclo(), 30)
        self.assertNotIn("SEGREDO-INESPERADO", self.estado.snapshot()["status"])
        self.assertIn("logs/guardiao.log", self.estado.snapshot()["status"])

    def test_token_recusado(self):
        mon = self.montar([RespFalsa(401, {})])
        self.assertEqual(mon.executar_ciclo(), 60)
        self.assertEqual(mon.executar_ciclo(), 120)
        self.assertIn("Trocar_Credenciais", self.estado.snapshot()["status"])

    def test_429_respeita_retry_after(self):
        mon = self.montar([RespFalsa(429, {}, {"Retry-After": "75"}), self.fila()])
        self.assertEqual(mon.executar_ciclo(), 75.0)
        self.assertIn("75 s", self.estado.snapshot()["status"])
        self.assertEqual(mon.executar_ciclo(), 30.0)

    def test_degraus_do_expand_quando_a_api_recusa(self):
        mon = self.montar([RespFalsa(400, {}), RespFalsa(400, {}), self.fila(ticket_bruto(1))])
        self.assertEqual(mon.executar_ciclo(), 1.0)
        self.assertEqual(mon.executar_ciclo(), 1.0)
        self.assertEqual(mon.executar_ciclo(), 30.0)
        expands = [c["$expand"] for c in self.cliente.chamadas]
        self.assertIn("$top=1", expands[0])
        self.assertIn("actions($select=description)", expands[1])
        self.assertNotIn("$top=1", expands[1])
        self.assertNotIn("actions", expands[2])
        self.assertEqual(mon.variante, 2)
        self.assertNotIn("actions", self.cliente.chamadas[-1]["$expand"])

    def test_400_em_todos_os_degraus_vira_erro_com_backoff(self):
        mon = self.montar([RespFalsa(400, {}, texto="Bad filter token=SEGREDO-NO-CORPO")])
        with self.assertLogs("guardiao", level="ERROR"):
            esperas = [mon.executar_ciclo() for _ in range(4)]
        self.assertEqual(esperas, [1.0, 1.0, 30.0, 60.0])

    def test_parametros_da_consulta(self):
        mon = self.montar([self.fila()])
        mon.executar_ciclo()
        p = self.cliente.chamadas[0]
        self.assertEqual((p["$filter"], p["$orderby"], p["$top"]), ("status eq 'Novo'", "id desc", 50))
        self.assertNotIn("token", p)  # o token é responsabilidade do ClienteMovidesk

    def test_diagnostico_grava_csv_sem_duplicar(self):
        mon = self.montar([self.fila(ticket_bruto(1), ticket_bruto(2, assunto="Cadastro de produto", desc="x"))])
        caminho = os.path.join(self.tmp, "diag.csv")
        mon.diagnostico = m.Diagnostico(caminho)
        mon.executar_ciclo()
        mon.executar_ciclo()
        with open(caminho, "rb") as f:
            bruto = f.read()
        self.assertTrue(bruto.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(bruto.count(b"\xef\xbb\xbf"), 1)
        linhas = bruto.decode("utf-8-sig").strip().splitlines()
        self.assertEqual(len(linhas), 3)  # cabeçalho + 2 tickets (1 só vez cada)
        self.assertIn("ACEITO", linhas[1])
        self.assertIn("descartado", linhas[2])

    def test_loop_nao_morre_com_excecao(self):
        class Parar:
            def __init__(self):
                self.n, self.esperas = 3, []

            def is_set(self):
                return self.n <= 0

            def wait(self, t):
                self.esperas.append(t)
                self.n -= 1

        chamadas = []

        def ciclo():
            chamadas.append(1)
            if len(chamadas) == 1:
                raise RuntimeError("bug")
            return 0.0

        p = Parar()
        with self.assertLogs("guardiao", level="ERROR"):
            m.executar_em_loop("teste", ciclo, p)
        self.assertEqual(len(chamadas), 3)
        self.assertEqual(p.esperas[0], 60.0)


# ----------------------------------------------------------------------------- diagnóstico (CSV)
class TestDiagnostico(BaseTeste):
    def c(self, relevante=True):
        return m.Classificacao(relevante, "ok" if relevante else "sem_produto", [], [])

    def linhas(self, caminho):
        import csv
        with open(caminho, encoding="utf-8-sig", newline="") as f:
            return list(csv.reader(f, delimiter=";"))

    def test_formula_do_excel_e_neutralizada(self):
        caminho = os.path.join(self.tmp, "d.csv")
        d = m.Diagnostico(caminho)
        perigosos = ['=HYPERLINK("http://x","clique")', "+cmd|' /C calc'!A0", "-2+3", "@SUM(1)"]
        for i, assunto in enumerate(perigosos + ["normal"]):
            d.registrar({"id": i, "assunto": assunto}, self.c())
        assuntos = [l[-1] for l in self.linhas(caminho)[1:]]
        self.assertTrue(all(a.startswith("'") for a in assuntos[:4]), assuntos)
        self.assertEqual(assuntos[4], "normal")

    def test_caractere_invalido_no_assunto_nao_derruba(self):
        caminho = os.path.join(self.tmp, "d.csv")
        m.Diagnostico(caminho).registrar({"id": 1, "assunto": "Protheus \ud83d fora"}, self.c())
        self.assertEqual(len(self.linhas(caminho)), 2)

    def test_arquivo_em_uso_nao_marca_como_visto_e_tenta_de_novo(self):
        caminho = os.path.join(self.tmp, "d.csv")
        os.mkdir(caminho)  # abrir "como arquivo" falha, como quando o Excel está com o CSV aberto
        d = m.Diagnostico(caminho)
        with self.assertLogs("guardiao", level="WARNING"):
            d.registrar({"id": 1, "assunto": "x"}, self.c())
        os.rmdir(caminho)
        d.registrar({"id": 1, "assunto": "x"}, self.c())  # antes: o ticket nunca mais era gravado
        self.assertEqual(len(self.linhas(caminho)), 2)


# ----------------------------------------------------------------------------- placar
class ClientePaginado:
    def __init__(self, dataset, pagina_com_erro=None, status_erro=500, rejeitar_basestatus=False):
        self.dataset = dataset
        self.erro = pagina_com_erro
        self.status_erro = status_erro
        self.rejeitar_basestatus = rejeitar_basestatus
        self.chamadas = []

    def get_tickets(self, params, timeout=20):
        self.chamadas.append(dict(params))
        if self.rejeitar_basestatus and "baseStatus" in params["$filter"]:
            return RespFalsa(400, {})
        skip, top = params["$skip"], params["$top"]
        if self.erro is not None and skip // top == self.erro:
            return RespFalsa(self.status_erro, {}, {"Retry-After": "90"} if self.status_erro == 429 else {})
        return RespFalsa(200, self.dataset[skip: skip + top])


AGORA = datetime(2026, 12, 10, 15, 0, tzinfo=m.FUSO_BRASIL)  # quinta-feira; semana começa em 07/12


def concluido(i, dono="Ana Souza", dono_id="42", email="ana@x.com", resolvido="2026-12-10T15:00:00",
              base="Resolved", status="Resolvido", fechado=None, ultima=None):
    return {"id": i, "status": status, "baseStatus": base, "resolvedIn": resolvido, "closedIn": fechado,
            "lastUpdate": ultima or resolvido or fechado,
            "owner": {"id": dono_id, "businessName": dono, "email": email}}


class TestMetricas(BaseTeste):
    def montar(self, cliente, analista="Ana Souza", **cfg_extra):
        self.cfg = cfg_padrao(**cfg_extra)
        self.estado = m.Estado(self.cfg)
        self.esperas = []
        self.cliente = cliente
        self.mon = m.MonitorMetricas(self.cfg, cliente, analista, self.estado,
                                     dormir=self.esperas.append, agora=lambda: AGORA)
        return self.mon

    def metricas(self):
        return self.estado.snapshot()["metricas"]

    def test_contagem_por_periodo_com_fuso_do_brasil(self):
        ds = [
            concluido(1, resolvido="2026-12-10T15:00:00"),                 # hoje 12:00 BRT
            concluido(2, resolvido="2026-12-08T13:00:00"),                 # terça: semana + mês
            concluido(3, resolvido="2026-12-02T13:00:00"),                 # só mês
            concluido(4, resolvido="2026-12-01T02:00:00"),                 # 30/11 23:00 BRT: fora!
            concluido(5, dono="Carlos", dono_id="99", email="c@x.com"),    # de outro analista
            concluido(6, resolvido=None, base="Closed", status="Fechado", fechado="2026-12-10T14:00:00"),
            concluido(7, base="InAttendance", status="Em atendimento"),    # não concluído
        ]
        self.montar(ClientePaginado(ds))
        self.assertEqual(self.mon.executar_ciclo(), 180.0)
        r = self.metricas()
        self.assertEqual((r["hoje"], r["semana"], r["mes"]), (2, 3, 4))
        self.assertEqual((r["ids"], r["erro"], r["aviso"], r["incompleto"]), (["42"], "", "", False))
        self.assertEqual(r["atualizado_em"], "15:00:00")

    def test_nome_nao_casa_por_pedaco(self):
        # o v2 contava os tickets de "Mariana Souza" para "Ana Souza" e para "Ana"
        for analista in ("Ana Souza", "Ana"):
            self.montar(ClientePaginado([concluido(1, dono="Mariana Souza", dono_id="7", email="m@x.com")]), analista)
            self.mon.executar_ciclo()
            r = self.metricas()
            self.assertEqual((r["hoje"], r["mes"], r["ids"]), (0, 0, []), analista)
            self.assertIn("Nenhum ticket concluído", r["aviso"])

    def test_email_e_a_forma_mais_segura(self):
        ds = [concluido(1, dono="Mariana Souza", dono_id="7", email="mariana@x.com"),
              concluido(2, dono="Ana Souza", dono_id="42", email="ana@x.com")]
        self.montar(ClientePaginado(ds), "ANA@x.com")
        self.mon.executar_ciclo()
        self.assertEqual((self.metricas()["hoje"], self.metricas()["ids"]), (1, ["42"]))

    def test_nome_parcial_so_vale_se_for_unico(self):
        um = [concluido(1, dono="Rafael Lima Junior", dono_id="1", email="a@x.com")]
        self.montar(ClientePaginado(um), "Rafael Lima")
        self.mon.executar_ciclo()
        self.assertEqual((self.metricas()["hoje"], self.metricas()["aviso"]), (1, ""))

        dois = um + [concluido(2, dono="Rafael Lima Neto", dono_id="2", email="b@x.com")]
        self.montar(ClientePaginado(dois), "Rafael Lima")
        self.mon.executar_ciclo()
        self.assertEqual(self.metricas()["hoje"], 0)
        self.assertIn("mais de um responsável", self.metricas()["aviso"])

    def test_resolver_responsavel_casos_diretos(self):
        donos = {"1": {"nome_norm": "ana souza", "email": "a@x.com"},
                 "2": {"nome_norm": "ana souza", "email": "b@x.com"}}
        ids, aviso = m.resolver_responsavel(donos, "Ana Souza")
        self.assertEqual(ids, {"1", "2"})
        self.assertIn("mais de um", aviso)
        self.assertEqual(m.resolver_responsavel(donos, "b@x.com"), ({"2"}, ""))
        self.assertEqual(m.resolver_responsavel(donos, "")[0], set())

    def test_falha_no_meio_nao_publica_resultado_parcial(self):
        ds = [concluido(i, dono="Ana Souza" if i % 10 == 0 else "Carlos", dono_id="42" if i % 10 == 0 else "99")
              for i in range(1, 251)]
        self.montar(ClientePaginado(ds))
        self.mon.executar_ciclo()
        antes = self.metricas()
        self.assertEqual(antes["mes"], 25)

        self.mon.cliente = ClientePaginado(ds, pagina_com_erro=1)  # 2ª página dá HTTP 500
        self.assertEqual(self.mon.executar_ciclo(), 180.0)
        depois = self.metricas()
        self.assertEqual((depois["hoje"], depois["mes"]), (25, 25))   # mantém os valores certos
        self.assertEqual(depois["atualizado_em"], antes["atualizado_em"])
        self.assertIn("HTTP 500", depois["erro"])
        self.assertIn("mantendo", depois["erro"])

        self.mon.cliente = ClientePaginado(ds)  # voltou: o erro some
        self.mon.executar_ciclo()
        self.assertEqual(self.metricas()["erro"], "")

    def test_429_espera_o_retry_after_sem_perder_valores(self):
        ds = [concluido(1)]
        self.montar(ClientePaginado(ds))
        self.mon.executar_ciclo()
        self.mon.cliente = ClientePaginado(ds, pagina_com_erro=0, status_erro=429)
        self.assertEqual(self.mon.executar_ciclo(), 90.0)
        self.assertEqual(self.metricas()["hoje"], 1)
        self.assertIn("Limite de requisições", self.metricas()["erro"])

    def test_limite_de_paginas_avisa_e_respeita_o_ritmo_da_api(self):
        ds = [concluido(i, dono="Carlos", dono_id="99") for i in range(1, 1701)]
        cli = ClientePaginado(ds)
        self.montar(cli, max_paginas_metricas=15, pausa_entre_paginas_segundos=10)
        self.mon.executar_ciclo()
        r = self.metricas()
        self.assertTrue(r["incompleto"])
        self.assertIn("possivelmente incompleto", r["aviso"])
        self.assertEqual(len(cli.chamadas), 15)
        self.assertEqual(self.esperas, [10] * 14)   # pausa entre as páginas (≤ 6 req/min do placar)

    def test_pagina_final_parcial_e_completa(self):
        cli = ClientePaginado([concluido(i) for i in range(1, 251)])
        self.montar(cli)
        self.mon.executar_ciclo()
        self.assertFalse(self.metricas()["incompleto"])
        self.assertEqual(len(cli.chamadas), 3)
        self.assertEqual(self.esperas, [10, 10])

    def test_fallback_do_basestatus_e_lembrado(self):
        cli = ClientePaginado([concluido(1)], rejeitar_basestatus=True)
        self.montar(cli)
        self.mon.executar_ciclo()
        self.mon.executar_ciclo()
        filtros = [c["$filter"] for c in cli.chamadas]
        self.assertEqual([("baseStatus" in f) for f in filtros], [True, False, False])  # só tenta 1x
        self.assertEqual(self.metricas()["hoje"], 1)

    def test_filtro_extra_e_aplicado(self):
        cli = ClientePaginado([concluido(1)])
        self.montar(cli, filtro_extra_metricas="owner/id eq '42'")
        self.mon.executar_ciclo()
        self.assertTrue(cli.chamadas[0]["$filter"].endswith("and (owner/id eq '42')"))

    def test_janela_de_busca_cobre_semana_e_mes(self):
        cli = ClientePaginado([])
        self.montar(cli)
        self.mon.executar_ciclo()
        self.assertIn("lastUpdate ge 2026-11-30T03:00:00Z", cli.chamadas[0]["$filter"])  # 1 dia antes de 01/12 BRT


# ----------------------------------------------------------------------------- estado
class TestEstado(unittest.TestCase):
    def test_alertas_sequenciais_e_limitados(self):
        e = m.Estado(cfg_padrao())
        for i in range(25):
            e.registrar_alerta({"id": i, "cliente": "c", "assunto": "a", "grupos": [{"nome": "G"}]})
        a = e.snapshot()["alertas"]
        self.assertEqual((len(a), a[0]["seq"], a[-1]["seq"]), (20, 6, 25))
        self.assertEqual(a[-1]["grupos"], ["G"])

    def test_avisos_entram_e_saem(self):
        e = m.Estado(cfg_padrao())
        e.definir_aviso("b", "segundo")
        e.definir_aviso("a", "primeiro")
        self.assertEqual(e.snapshot()["avisos"], ["primeiro", "segundo"])
        e.definir_aviso("a", "")
        self.assertEqual(e.snapshot()["avisos"], ["segundo"])

    def test_snapshot_e_serializavel_e_tem_sla(self):
        e = m.Estado(cfg_padrao(sla_amarelo_minutos=5, sla_vermelho_minutos=9))
        s = e.snapshot()
        json.dumps(s)
        self.assertEqual(s["sla"], {"amarelo_min": 5, "vermelho_min": 9})
        self.assertEqual(s["versao"], m.VERSAO)
        self.assertTrue(s["boot_id"])  # muda a cada início: o painel aberto percebe que o monitor reiniciou
        self.assertNotEqual(m.Estado(cfg_padrao()).snapshot()["boot_id"], s["boot_id"])


# ----------------------------------------------------------------------------- servidor do painel
@unittest.skipUnless(TEM_FLASK, "Flask não instalado")
class TestApp(unittest.TestCase):
    def setUp(self):
        self.estado = m.Estado(cfg_padrao())
        self.client = m.criar_app(self.estado, os.path.join(RAIZ, "painel.html")).test_client()

    def test_host_estranho_e_bloqueado(self):
        # DNS rebinding: o navegador acredita estar em "evil.example", mas o IP é 127.0.0.1
        for base in ("http://evil.example:5000", "http://127.0.0.1.evil.example", "http://[::1]:5000"):
            self.assertEqual(self.client.get("/api/dados", base_url=base).status_code, 403, base)
            self.assertEqual(self.client.get("/", base_url=base).status_code, 403, base)
        for base in ("http://127.0.0.1:5000", "http://localhost:5000", "http://localhost"):
            self.assertEqual(self.client.get("/api/dados", base_url=base).status_code, 200, base)

    def test_csp_com_nonce_sem_unsafe_inline(self):
        base = "http://127.0.0.1:5000"
        r1, r2 = self.client.get("/", base_url=base), self.client.get("/", base_url=base)
        csp1 = r1.headers["Content-Security-Policy"]
        self.assertNotIn("unsafe-inline", csp1)
        nonce = csp1.split("script-src 'nonce-")[1].split("'")[0]
        corpo = r1.get_data(as_text=True)
        self.assertEqual(corpo.count(f'nonce="{nonce}"'), 2)  # <style> e <script>
        self.assertNotIn("__NONCE__", corpo)
        self.assertNotEqual(nonce, r2.headers["Content-Security-Policy"].split("script-src 'nonce-")[1].split("'")[0])
        self.assertIn("frame-ancestors 'none'", csp1)

    def test_api_e_cabecalhos(self):
        r = self.client.get("/api/dados", base_url="http://127.0.0.1:5000")
        for chave in ("status", "status_ok", "avisos", "fila", "descartados", "alertas", "metricas", "sla", "versao",
                      "boot_id"):
            self.assertIn(chave, r.get_json())
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'none'", r.headers["Content-Security-Policy"])
        self.assertEqual(self.client.get("/favicon.ico", base_url="http://127.0.0.1:5000").status_code, 204)
        self.assertEqual(self.client.get("/nao-existe", base_url="http://127.0.0.1:5000").status_code, 404)


# ----------------------------------------------------------------------------- credenciais
class KeyringFalso:
    def __init__(self, falha_ao_gravar=False, dados=None):
        self.dados = dict(dados or {})
        self.falha = falha_ao_gravar

    def get_password(self, servico, nome):
        return self.dados.get((servico, nome))

    def set_password(self, servico, nome, valor):
        if self.falha:
            raise RuntimeError("sem backend")
        self.dados[(servico, nome)] = valor


class WinregFalso:
    HKEY_CURRENT_USER = object()
    KEY_SET_VALUE = 2

    def __init__(self, valores):
        self.valores = dict(valores)

    def OpenKey(self, chave, sub, reservado=0, acesso=1):  # noqa: N802 (nome da API real)
        class Chave:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False
        return Chave()

    def QueryValueEx(self, chave, nome):  # noqa: N802
        if nome not in self.valores:
            raise FileNotFoundError(nome)
        return self.valores[nome], 1

    def DeleteValue(self, chave, nome):  # noqa: N802
        if nome not in self.valores:
            raise FileNotFoundError(nome)
        del self.valores[nome]


class TestCredenciais(BaseTeste):
    def com_keyring(self, kr):
        p = mock.patch.object(m, "_keyring", return_value=kr)
        p.start()
        self.addCleanup(p.stop)

    def com_registro(self, valores):
        wr = WinregFalso(valores)
        p = mock.patch.object(m, "_winreg", return_value=wr)
        p.start()
        self.addCleanup(p.stop)
        return wr

    def limpar_ambiente(self):
        for n in m.NOMES_CREDENCIAIS:
            os.environ.pop(n, None)

    def test_ordem_de_leitura_keyring_ambiente_registro(self):
        self.limpar_ambiente()
        kr = KeyringFalso(dados={(m.SERVICO_KEYRING, m.VAR_TOKEN): "do-keyring"})
        self.com_keyring(kr)
        self.com_registro({m.VAR_TOKEN: "do-registro", m.VAR_WEBHOOK: "webhook-do-registro"})
        os.environ[m.VAR_TOKEN] = "do-ambiente"
        os.environ[m.VAR_ANALISTA] = "do-ambiente-analista"
        self.assertEqual(m.ler_segredo(m.VAR_TOKEN), ("do-keyring", "keyring"))      # o novo vale mais que o antigo
        del kr.dados[(m.SERVICO_KEYRING, m.VAR_TOKEN)]
        self.assertEqual(m.ler_segredo(m.VAR_TOKEN), ("do-ambiente", "ambiente"))
        del os.environ[m.VAR_TOKEN]
        self.assertEqual(m.ler_segredo(m.VAR_TOKEN), ("do-registro", "registro"))
        self.assertEqual(m.ler_segredo(m.VAR_ANALISTA), ("do-ambiente-analista", "ambiente"))
        self.assertEqual(m.ler_segredo("NAO_EXISTE"), ("", ""))

    def test_sem_keyring_instalado(self):
        self.limpar_ambiente()
        self.com_keyring(None)
        self.com_registro({})
        self.assertFalse(m.salvar_segredo(m.VAR_TOKEN, "abc"))     # não persistiu
        self.assertEqual(os.environ[m.VAR_TOKEN], "abc")           # mas vale nesta execução

    def test_keyring_que_falha_nao_derruba(self):
        self.limpar_ambiente()
        self.com_keyring(KeyringFalso(falha_ao_gravar=True))
        self.assertFalse(m.salvar_segredo(m.VAR_TOKEN, "abc"))

    def test_registro_legado_leitura_e_remocao(self):
        wr = self.com_registro({m.VAR_TOKEN: " tok-antigo ", m.VAR_ANALISTA: "Ana"})
        self.assertEqual(m._ler_registro_legado(m.VAR_TOKEN), "tok-antigo")
        self.assertEqual(m._ler_registro_legado(m.VAR_WEBHOOK), "")
        self.assertTrue(m._apagar_registro_legado(m.VAR_TOKEN))
        self.assertFalse(m._apagar_registro_legado(m.VAR_TOKEN))   # já não existe
        self.assertNotIn(m.VAR_TOKEN, wr.valores)

    def test_enter_mantem_o_valor_atual_e_so_muda_o_que_foi_digitado(self):
        self.limpar_ambiente()
        kr = KeyringFalso(dados={(m.SERVICO_KEYRING, m.VAR_TOKEN): "token-atual-123456",
                                 (m.SERVICO_KEYRING, m.VAR_WEBHOOK): "https://discord.com/api/webhooks/1/abc",
                                 (m.SERVICO_KEYRING, m.VAR_ANALISTA): "Ana Souza"})
        self.com_keyring(kr)
        self.com_registro({})
        with mock.patch("getpass.getpass", side_effect=["", ""]), \
                mock.patch("builtins.input", side_effect=["ana@x.com"]), \
                mock.patch.object(m, "testar_token") as t_token, \
                mock.patch.object(m, "validar_webhook") as t_hook, \
                contextlib.redirect_stdout(io.StringIO()):
            valores = m.configurar_credenciais(cfg_padrao())
        self.assertEqual(valores[m.VAR_TOKEN], "token-atual-123456")
        self.assertEqual(kr.dados[(m.SERVICO_KEYRING, m.VAR_ANALISTA)], "ana@x.com")
        self.assertEqual(kr.dados[(m.SERVICO_KEYRING, m.VAR_TOKEN)], "token-atual-123456")
        t_token.assert_not_called()   # nada novo para testar
        t_hook.assert_not_called()

    def test_token_novo_e_testado_e_webhook_invalido_e_recusado_na_digitacao(self):
        self.limpar_ambiente()
        kr = KeyringFalso()
        self.com_keyring(kr)
        self.com_registro({})
        with mock.patch("getpass.getpass", side_effect=["token-novo-123456", "http://golpe.com/x",
                                                        "https://discord.com/api/webhooks/9/segredo-9"]), \
                mock.patch("builtins.input", side_effect=["Ana Souza"]), \
                mock.patch.object(m, "testar_token", return_value=(True, "token aceito")) as t_token, \
                mock.patch.object(m, "validar_webhook", return_value=m.ResultadoEnvio(True)), \
                mock.patch.object(m, "enviar_discord", return_value=m.ResultadoEnvio(True)) as t_envio, \
                contextlib.redirect_stdout(io.StringIO()) as saida:
            m.configurar_credenciais(cfg_padrao())
        self.assertIn("URL inválida", saida.getvalue())
        self.assertNotIn("token-novo-123456", saida.getvalue())     # nunca ecoa o segredo inteiro
        t_token.assert_called_once()
        t_envio.assert_called_once()
        self.assertEqual(kr.dados[(m.SERVICO_KEYRING, m.VAR_WEBHOOK)], "https://discord.com/api/webhooks/9/segredo-9")

    def test_avisa_quando_nao_ha_cofre_utilizavel(self):
        self.limpar_ambiente()
        self.com_registro({})
        for kr in (None, KeyringFalso(falha_ao_gravar=True)):
            self.com_keyring(kr)
            kr_quebrado = kr is not None
            if kr_quebrado:  # biblioteca instalada, mas o cofre recusa qualquer acesso
                kr.get_password = mock.Mock(side_effect=RuntimeError("bloqueado"))
            with mock.patch("getpass.getpass", side_effect=["token-novo-123456", "https://discord.com/api/webhooks/9/x"]), \
                    mock.patch("builtins.input", side_effect=["Ana"]), \
                    mock.patch.object(m, "testar_token", return_value=(True, "ok")), \
                    mock.patch.object(m, "validar_webhook", return_value=m.ResultadoEnvio(True)), \
                    mock.patch.object(m, "enviar_discord", return_value=m.ResultadoEnvio(True)), \
                    contextlib.redirect_stdout(io.StringIO()) as saida:
                m.configurar_credenciais(cfg_padrao())
            texto = saida.getvalue()
            self.assertIn("Não consegui acessar o Gerenciador de Credenciais", texto)
            self.assertIn("vale só até fechar esta janela", texto)
            self.assertNotIn("criptografado", texto)
            self.assertEqual(os.environ[m.VAR_TOKEN], "token-novo-123456")  # funciona nesta execução

    def test_obter_credenciais_migra_copias_antigas_para_o_keyring(self):
        self.limpar_ambiente()
        kr = KeyringFalso()
        self.com_keyring(kr)
        self.com_registro({})
        os.environ.update({m.VAR_TOKEN: "tok-v2-123456", m.VAR_WEBHOOK: "https://discord.com/api/webhooks/1/zz",
                           m.VAR_ANALISTA: "Ana"})
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            token, webhook, analista = m.obter_credenciais(cfg_padrao())
        self.assertEqual((token, analista), ("tok-v2-123456", "Ana"))
        self.assertEqual(kr.dados[(m.SERVICO_KEYRING, m.VAR_TOKEN)], "tok-v2-123456")
        self.assertIn("Trocar_Credenciais", saida.getvalue())

    def test_limpeza_do_registro_so_apaga_o_que_ja_esta_no_keyring(self):
        wr = self.com_registro({m.VAR_TOKEN: "x", m.VAR_WEBHOOK: "y", m.VAR_ANALISTA: "z"})
        self.com_keyring(KeyringFalso(dados={(m.SERVICO_KEYRING, m.VAR_TOKEN): "x",
                                             (m.SERVICO_KEYRING, m.VAR_ANALISTA): "z"}))
        with mock.patch("builtins.input", return_value=""), contextlib.redirect_stdout(io.StringIO()):
            m._oferecer_limpeza_registro()
        self.assertEqual(wr.valores, {m.VAR_WEBHOOK: "y"})   # o webhook não está no keyring: a cópia fica

    def test_limpeza_do_registro_respeita_o_nao(self):
        wr = self.com_registro({m.VAR_TOKEN: "x"})
        self.com_keyring(KeyringFalso(dados={(m.SERVICO_KEYRING, m.VAR_TOKEN): "x"}))
        with mock.patch("builtins.input", return_value="n"), contextlib.redirect_stdout(io.StringIO()):
            m._oferecer_limpeza_registro()
        self.assertEqual(wr.valores, {m.VAR_TOKEN: "x"})

    def test_limpeza_nao_e_oferecida_sem_keyring(self):
        wr = self.com_registro({m.VAR_TOKEN: "x"})
        self.com_keyring(None)
        with mock.patch("builtins.input", side_effect=AssertionError("não deveria perguntar")):
            m._oferecer_limpeza_registro()
        self.assertEqual(wr.valores, {m.VAR_TOKEN: "x"})

    def test_limpeza_e_oferecida_mesmo_dando_enter_em_tudo(self):
        # usuário da v2: o programa já migrou tudo ao abrir; em Trocar_Credenciais ele só dá Enter
        self.limpar_ambiente()
        self.com_keyring(KeyringFalso(dados={
            (m.SERVICO_KEYRING, m.VAR_TOKEN): "token-v2-123456",
            (m.SERVICO_KEYRING, m.VAR_WEBHOOK): "https://discord.com/api/webhooks/1/zz",
            (m.SERVICO_KEYRING, m.VAR_ANALISTA): "Ana"}))
        wr = self.com_registro({m.VAR_TOKEN: "token-v2-123456", m.VAR_WEBHOOK: "https://discord.com/api/webhooks/1/zz",
                                m.VAR_ANALISTA: "Ana"})
        with mock.patch("getpass.getpass", side_effect=["", ""]), \
                mock.patch("builtins.input", side_effect=["", "s"]), \
                contextlib.redirect_stdout(io.StringIO()) as saida:
            m.configurar_credenciais(cfg_padrao())
        self.assertEqual(wr.valores, {})                        # as 3 cópias em texto puro foram apagadas
        self.assertIn("sair do Windows", saida.getvalue())      # e avisa que o logoff é que limpa o que já está aberto

    def test_formato_do_webhook_e_mascara(self):
        self.assertEqual(m._erro_formato_webhook("https://discord.com/api/webhooks/123/abc_DEF-1"), "")
        self.assertEqual(m._erro_formato_webhook("https://canary.discord.com/api/v10/webhooks/123/abc"), "")
        for ruim in ("http://discord.com/api/webhooks/1/a", "https://exemplo.com/api/webhooks/1/a",
                     "https://discord.com/api/webhooks/abc/a", "discord"):
            self.assertNotEqual(m._erro_formato_webhook(ruim), "", ruim)
        self.assertEqual(m.mascarar("1234567890abcd"), "****abcd")
        self.assertEqual(m.mascarar("abc"), "***")
        self.assertEqual(m.mascarar(""), "(vazio)")


# ----------------------------------------------------------------------------- programa principal
class TestPrincipal(BaseTeste):
    def test_porta_livre(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
        try:
            self.assertFalse(m.porta_livre("127.0.0.1", porta))
        finally:
            s.close()
        self.assertTrue(m.porta_livre("127.0.0.1", porta))

    def test_config_invalida_para_com_mensagem_clara(self):
        caminho = os.path.join(self.tmp, "c.json")
        with open(caminho, "w", encoding="utf-8") as f:
            f.write('{"porta": 5000,}')
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(m.main(["--arquivo-config", caminho]), 1)
        self.assertIn("config.json", saida.getvalue())

    def test_desativar_selecao_do_console_so_mexe_no_bit_do_quickedit(self):
        import ctypes
        chamadas = {}

        class Kernel32:
            @staticmethod
            def GetStdHandle(n):  # noqa: N802
                chamadas["handle"] = n
                return 7

            @staticmethod
            def GetConsoleMode(handle, ref):  # noqa: N802
                ref._obj.value = 0x01F7  # inclui QuickEdit (0x40); sem ENABLE_EXTENDED_FLAGS (0x80)
                return 1

            @staticmethod
            def SetConsoleMode(handle, modo):  # noqa: N802
                chamadas["modo"] = modo
                return 1

        windll = mock.Mock(kernel32=Kernel32)
        with mock.patch.object(ctypes, "windll", windll, create=True), mock.patch.object(os, "name", "nt"):
            self.assertTrue(m.desativar_selecao_do_console())
        self.assertEqual(chamadas["handle"], -10)
        self.assertEqual(chamadas["modo"], (0x01F7 & ~0x40) | 0x80)
        self.assertFalse(chamadas["modo"] & 0x40)          # QuickEdit desligado
        self.assertTrue(chamadas["modo"] & 0x01)           # demais bits preservados

    def test_desativar_selecao_do_console_fora_do_windows_ou_sem_console(self):
        self.assertFalse(m.desativar_selecao_do_console())  # Linux/macOS: não faz nada
        import ctypes

        class SemConsole:
            @staticmethod
            def GetStdHandle(n):  # noqa: N802
                return 7

            @staticmethod
            def GetConsoleMode(handle, ref):  # noqa: N802
                return 0   # entrada redirecionada

        with mock.patch.object(ctypes, "windll", mock.Mock(kernel32=SemConsole), create=True), \
                mock.patch.object(os, "name", "nt"):
            self.assertFalse(m.desativar_selecao_do_console())

    def test_argumentos(self):
        a = m._argumentos(["--config", "--open-browser", "--diagnostico"])
        self.assertTrue(a.config and a.open_browser and a.diagnostico)
        self.assertFalse(m._argumentos([]).config)


if __name__ == "__main__":
    unittest.main(verbosity=2)
