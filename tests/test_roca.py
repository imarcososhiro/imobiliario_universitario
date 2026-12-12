"""Testes da Roca contra um site falso que serve o sitemap e as páginas salvas em tests/fixtures/roca.

As páginas são reais (salvas em 12/12/2026 com tests/salvar_fixture.py), enxutas: sem scripts, CSS e classes.
"""
from pathlib import Path

import httpx
import pytest

from scraper import roca
from scraper.coleta import coletar
from scraper.download import criar_cliente

PASTA = Path(__file__).parent / "fixtures" / "roca"
SITEMAP = (PASTA / "sitemap.xml").read_text(encoding="utf-8")
PAGINAS = {
    "/imovel/locacao/apartamentos/sao-carlos/centro-edificio-studio-asia/191": "kitnet_com_desconto",
    "/imovel/locacao/casas/sao-carlos/jardim-macarengo/10010": "casa_comercial",
    "/imovel/locacao/casas/sao-carlos/vila-nossa-senhora-de-fatima/1274": "disponivel_em_breve",
    "/imovel/venda-e-locacao/casas/sao-carlos/centro/7112": "venda_e_locacao",
}


def pagina(nome: str) -> str:
    return (PASTA / f"{nome}.html").read_text(encoding="utf-8")


def ler(caminho: str):
    return roca.extrair_imovel(pagina(PAGINAS[caminho]), roca.SITE + caminho, coletado_em="2026-12-12")


def responder_roca(pedidos=None, sitemap=SITEMAP, **substituicoes):
    """O sitemap e as páginas da Roca; o que não está nas fixtures responde 404 (imóvel que saiu do site)."""
    paginas = {caminho: pagina(nome) for caminho, nome in PAGINAS.items()} | substituicoes

    def responder(request):
        caminho = request.url.raw_path.decode()
        if pedidos is not None:
            pedidos.append(caminho)
        if caminho == "/sitemaps/propertys.xml":
            return httpx.Response(200, text=sitemap)
        if caminho in paginas:
            return httpx.Response(200, text=paginas[caminho])
        return httpx.Response(404)
    return responder


def test_sitemap_so_traz_casas_e_apartamentos_para_alugar_em_sao_carlos():
    imoveis = roca.listar_imoveis(SITEMAP)
    # Ficam de fora: um apartamento em Ribeirão Preto, um só à venda e um comercial
    assert sorted(imoveis) == [191, 1274, 7112, 10010, 99999]
    assert imoveis[7112] == "https://roca.com.br/imovel/venda-e-locacao/casas/sao-carlos/centro/7112"


def test_kitnet_com_desconto_de_pontualidade():
    imovel = ler("/imovel/locacao/apartamentos/sao-carlos/centro-edificio-studio-asia/191")
    assert (imovel.fonte, imovel.codigo, imovel.tipo, imovel.subtipo) == ("roca", 191, "Apartamento", "Kitnet")
    assert (imovel.bairro, imovel.situacao, imovel.finalidade) == ("Centro", "DISPONÍVEL", "Residencial")  # "CENTRO"
    assert imovel.titulo == "Kitnet para alugar no Centro, São Carlos, com 1 dormitório e garagem"
    # Como na Cardinali: aluguel cheio, aluguel com desconto e o total com o desconto (o "Total mensal" do site)
    assert (imovel.aluguel, imovel.aluguel_bonificado, imovel.condominio, imovel.iptu) == (1536.0, 1280.0, 229.86, 36.0)
    assert imovel.total_mensal == 1545.86
    assert (imovel.dormitorios, imovel.suites, imovel.banheiros, imovel.vagas) == (1, None, 1, 1)
    assert (imovel.area_util_m2, imovel.area_construida_m2, imovel.area_total_m2) == (40.0, None, 40.0)
    assert imovel.foto_url.startswith("https://s3.amazonaws.com/msys-imob-roca/imovel/fotos/191/")


def test_casa_comercial_fica_marcada_como_comercial():
    imovel = ler("/imovel/locacao/casas/sao-carlos/jardim-macarengo/10010")
    assert (imovel.tipo, imovel.subtipo, imovel.finalidade) == ("Casa", "Comercial", "Comercial")
    assert (imovel.condominio, imovel.iptu, imovel.total_mensal) == (None, 560.0, 18560.0)
    assert (imovel.dormitorios, imovel.suites, imovel.banheiros, imovel.vagas) == (4, 3, 5, 2)
    assert (imovel.area_construida_m2, imovel.area_total_m2) == (360.0, 741.0)


def test_valor_sob_consulta_fica_sem_total():
    imovel = ler("/imovel/locacao/casas/sao-carlos/vila-nossa-senhora-de-fatima/1274")
    assert (imovel.aluguel, imovel.total_mensal) == (None, None)
    assert imovel.situacao == "DISPONÍVEL EM BREVE"  # ainda alugado, com previsão de saída do inquilino
    assert (imovel.subtipo, imovel.bairro) == ("Padrão", "Vila Nossa Senhora de Fátima")


def test_imovel_a_venda_e_para_alugar_usa_o_valor_do_aluguel():
    imovel = ler("/imovel/venda-e-locacao/casas/sao-carlos/centro/7112")
    assert (imovel.aluguel, imovel.aluguel_bonificado, imovel.total_mensal) == (8000.4, 6667.0, 6667.0)
    assert (imovel.subtipo, imovel.bairro) == ("Sobrado", "Centro")  # trilha /imoveis/ em vez de /alugar/


@pytest.mark.parametrize("titulo, subtipo", [
    ("Kitnet para alugar no Centro", "Kitnet"),
    ("Kitchenette mobiliada", "Kitnet"),
    ("Kitchnet próxima à USP", "Kitnet"),
    ("Studio mobiliado no Jardim Lutfalla", "Studio"),
    ("Apartamento estúdio perto da UFSCar", "Studio"),
    ("Casa Comercial para alugar", "Comercial"),
    ("Sobrado à venda ou para alugar", "Sobrado"),
    ("Apartamento de 2 quartos no Centro", "Padrão"),
])
def test_subtipo_pelo_titulo(titulo, subtipo):
    assert roca.subtipo_do_titulo(titulo) == subtipo


def test_pagina_em_outro_formato_e_erro_com_o_html():
    with pytest.raises(roca.ErroDeExtracao, match="o site mudou") as erro:
        roca.extrair_imovel("<html><h1>Manutenção</h1></html>", roca.SITE + next(iter(PAGINAS)))
    assert erro.value.html == "<html><h1>Manutenção</h1></html>"


def test_coleta_completa():
    pedidos = []
    with criar_cliente(transport=httpx.MockTransport(responder_roca(pedidos))) as cliente:
        resultado = coletar(roca, cliente, hoje="2026-12-12")
    assert [imovel.codigo for imovel in resultado.imoveis] == [191, 1274, 7112, 10010]
    assert (resultado.anunciados, resultado.indisponiveis, resultado.falhas) == (5, 1, [])  # 99999 saiu do site
    assert pedidos[0] == "/sitemaps/propertys.xml" and len(pedidos) == 6


def test_sitemap_vazio_e_erro():
    vazio = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'
    with criar_cliente(transport=httpx.MockTransport(responder_roca(sitemap=vazio))) as cliente:
        with pytest.raises(roca.ErroDeExtracao, match="sitemap da Roca"):
            roca.listar_urls(cliente)
