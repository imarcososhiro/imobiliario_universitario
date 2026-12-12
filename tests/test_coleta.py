"""Testes da coleta completa contra um "site falso" que serve as fixtures salvas."""
import csv

import httpx
import pytest

from scraper import cardinali, coleta, roca
from scraper.coleta import Comparacao, Falha, ResultadoColeta, coletar, comparar, ler_anterior, validar
from scraper.download import criar_cliente
from scraper.modelo import COLUNAS, Imovel
from tests.conftest import ler_fixture
from tests.test_roca import responder_roca

LUTFALLA = "/alugar/Sao-Carlos/Apartamento/Padrao/Jardim-Lutfalla/241116"
CENTRO = "/alugar/Sao-Carlos/Apartamento/Padrao/Centro/241165"
SANTA_MONICA = "/Sao-Carlos/Apartamento/Padrao/Parque-Santa-Monica/240579"
VILA_MONTEIRO = "/alugar/Sao-Carlos/Casa/Padrao/Vila-Monteiro-Gleba-I/203503"
RETIRADO = "/alugar/Sao-Carlos/Apartamento/Padrao/Centro/999"


def listagem(total, *links):
    cards = "".join(f'<div class="card-imo"><a href="{link}">ver</a></div>' for link in links)
    return (f"<h1>{total} imóveis em São Carlos, SP para locação</h1>{cards}"
            '<ul class="pagination"><li><a href="JavaScript:void(0);">»</a></li></ul>')


def site_falso(instavel=(), **substituicoes):
    """Sites com as fixtures (Cardinali e Roca); os caminhos em `instavel` respondem HTTP 503 na primeira vez."""
    ja_falharam = set()
    roca = responder_roca()
    paginas = {
        "/alugar/Sao-Carlos/Apartamento?pag=1": listagem(4, LUTFALLA, CENTRO, "/comprar" + SANTA_MONICA, RETIRADO),
        "/alugar/Sao-Carlos/Casa?pag=1": listagem(1, VILA_MONTEIRO),
        LUTFALLA: ler_fixture("imovel_bonificacao"),
        CENTRO: ler_fixture("imovel_completo"),
        "/alugar" + SANTA_MONICA: ler_fixture("imovel_venda_e_aluguel"),
        VILA_MONTEIRO: ler_fixture("imovel_consulte"),
    }
    paginas.update(substituicoes)

    def responder(request):
        if request.url.host == "roca.com.br":
            return roca(request)
        caminho = request.url.raw_path.decode()
        if caminho in instavel and caminho not in ja_falharam:
            ja_falharam.add(caminho)
            return httpx.Response(503)
        if caminho in paginas:
            return httpx.Response(200, text=paginas[caminho])
        if caminho.startswith("/404"):
            return httpx.Response(200, text="não encontrado")
        return httpx.Response(302, headers={"Location": "/404.php"})

    return httpx.MockTransport(responder)


@pytest.fixture
def usar_site_falso(monkeypatch):
    def configurar(**substituicoes):
        transporte = site_falso(**substituicoes)
        monkeypatch.setattr(coleta, "criar_cliente", lambda: criar_cliente(transport=transporte))
    return configurar


def test_coleta_ponta_a_ponta():
    with criar_cliente(transport=site_falso()) as cliente:
        resultado = coletar(cardinali, cliente, hoje="2026-10-15")
    assert [imovel.codigo for imovel in resultado.imoveis] == [203503, 240579, 241116, 241165]
    assert resultado.anunciados == 5
    assert resultado.indisponiveis == 1
    assert resultado.falhas == []
    assert all(imovel.url.startswith(f"{cardinali.SITE}/alugar/") for imovel in resultado.imoveis)


def test_falha_em_um_anuncio_nao_derruba_a_coleta_e_guarda_o_html(tmp_path):
    with criar_cliente(transport=site_falso(**{CENTRO: "<html>layout novo</html>"})) as cliente:
        resultado = coletar(cardinali, cliente, pasta_falhas=tmp_path)
    assert len(resultado.imoveis) == 3
    [falha] = resultado.falhas
    assert falha.url.endswith(CENTRO)
    assert "ErroDeExtracao" in falha.motivo
    assert (tmp_path / falha.arquivo).read_text(encoding="utf-8") == "<html>layout novo</html>"


def test_coleta_conta_novas_tentativas():
    with criar_cliente(transport=site_falso(instavel={LUTFALLA, CENTRO})) as cliente:
        resultado = coletar(cardinali, cliente)
    assert resultado.falhas == []
    assert resultado.novas_tentativas == 2


def test_comparar_com_a_coleta_anterior(tmp_path):
    caminho = tmp_path / "anterior.csv"
    coleta.salvar_csv([
        Imovel(codigo=1, fonte="t", url="", tipo="", subtipo="", bairro="", total_mensal=1000.0),
        Imovel(codigo=2, fonte="t", url="", tipo="", subtipo="", bairro="", total_mensal=2000.0),
        Imovel(codigo=3, fonte="t", url="", tipo="", subtipo="", bairro="", total_mensal=None),
    ], caminho)
    hoje = [
        Imovel(codigo=1, fonte="t", url="", tipo="", subtipo="", bairro="", total_mensal=1000.0),
        Imovel(codigo=2, fonte="t", url="", tipo="", subtipo="", bairro="", total_mensal=1800.0),
        Imovel(codigo=4, fonte="t", url="", tipo="", subtipo="", bairro="", total_mensal=900.0),
    ]
    assert comparar(hoje, ler_anterior(caminho)["t"]) == Comparacao(novos=1, sairam=1, mudaram_de_preco=1)
    assert ler_anterior(tmp_path / "nao_existe.csv") is None
    assert comparar(hoje, None) is None  # fonte nova: nada para comparar


def imoveis_falsos(quantidade, fonte="teste"):
    return [Imovel(codigo=i, fonte=fonte, url="", tipo="", subtipo="", bairro="") for i in range(quantidade)]


def test_validar_aceita_coleta_normal():
    assert validar(ResultadoColeta(imoveis=imoveis_falsos(95)), quantidade_anterior=100) == []


def test_validar_recusa_coleta_vazia():
    assert validar(ResultadoColeta(), quantidade_anterior=None) == ["nenhum imóvel coletado"]


def test_validar_recusa_muitas_falhas():
    resultado = ResultadoColeta(imoveis=imoveis_falsos(80), falhas=[Falha("u", "erro")] * 20)
    assert "20 de 100 anúncios falharam" in validar(resultado, None)[0]


def test_validar_recusa_queda_brusca():
    assert "queda" in validar(ResultadoColeta(imoveis=imoveis_falsos(60)), quantidade_anterior=100)[0]


def rodar_main(tmp_path, saida):
    return coleta.main(["--saida", str(saida), "--falhas", str(tmp_path / "falhas")])


def test_main_grava_o_csv(tmp_path, usar_site_falso):
    usar_site_falso()
    saida = tmp_path / "imoveis.csv"
    assert rodar_main(tmp_path, saida) == 0
    assert not (tmp_path / "falhas").exists()  # sem falhas, nenhuma pasta de falhas

    with saida.open(encoding="utf-8", newline="") as arquivo:
        leitor = csv.DictReader(arquivo)
        linhas = list(leitor)
    assert leitor.fieldnames == COLUNAS
    # As duas imobiliárias no mesmo CSV, cada uma em ordem de código
    assert [(linha["fonte"], linha["codigo"]) for linha in linhas][:4] == [
        ("cardinali", "203503"), ("cardinali", "240579"), ("cardinali", "241116"), ("cardinali", "241165")]
    assert [linha["fonte"] for linha in linhas[4:]] == ["roca"] * 4
    assert linhas[0]["total_mensal"] == ""  # aluguel "Consulte-nos"
    assert linhas[2]["total_mensal"] == "1554.0"


def test_main_nao_sobrescreve_quando_a_coleta_encolhe(tmp_path, usar_site_falso):
    usar_site_falso()
    saida = tmp_path / "imoveis.csv"
    coleta.salvar_csv(imoveis_falsos(20, fonte="cardinali"), saida)  # a Cardinali cai de 20 para 4
    conteudo_anterior = saida.read_text(encoding="utf-8")

    assert rodar_main(tmp_path, saida) == 1
    assert saida.read_text(encoding="utf-8") == conteudo_anterior


def test_main_segue_se_a_listagem_mudar_e_guarda_o_html(tmp_path, usar_site_falso):
    usar_site_falso(**{"/alugar/Sao-Carlos/Apartamento?pag=1": "<html>layout novo</html>"})
    saida = tmp_path / "imoveis.csv"
    # A Cardinali fica de fora (sem coleta anterior para manter); a Roca é gravada
    assert rodar_main(tmp_path, saida) == coleta.SAIDA_PARCIAL
    assert {linha["fonte"] for linha in ler_csv(saida)} == {"roca"}
    falhas = tmp_path / "falhas"
    assert (falhas / "cardinali_listagem.html").read_text(encoding="utf-8") == "<html>layout novo</html>"
    with (falhas / "falhas.csv").open(encoding="utf-8", newline="") as arquivo:
        [registro] = list(csv.DictReader(arquivo))
    assert registro["arquivo"] == "cardinali_listagem.html" and "o site mudou" in registro["motivo"]


def test_main_escreve_resumo_no_github_actions(tmp_path, usar_site_falso, monkeypatch):
    usar_site_falso()
    resumo = tmp_path / "resumo.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(resumo))
    saida = tmp_path / "imoveis.csv"
    coleta.salvar_csv(imoveis_falsos(3, fonte="cardinali") + [
        Imovel(codigo=241116, fonte="cardinali", url="", tipo="", subtipo="", bairro="", total_mensal=1600.0)], saida)
    rodar_main(tmp_path, saida)
    texto = resumo.read_text(encoding="utf-8")
    assert "| | cardinali | roca |" in texto  # uma coluna por imobiliária
    assert "| Coletados | 4 | 4 |" in texto
    # Cardinali, comparada com a coleta anterior: 241116 baixou de 1.600 para 1.554; 3 novos; 3 saíram.
    # A Roca ainda não estava no CSV: nada para comparar
    assert "| Novos desde a última coleta | 3 | — |" in texto
    assert "| Saíram do site desde a última coleta | 3 | — |" in texto
    assert "| Mudaram de preço | 1 | — |" in texto


@pytest.fixture
def cardinali_bloqueada(monkeypatch):
    def responder(request):
        if request.url.host == "roca.com.br":
            return roca_falsa(request)
        return httpx.Response(403, text="Just a moment...")
    roca_falsa = responder_roca()
    transporte = httpx.MockTransport(responder)
    monkeypatch.setattr(coleta, "criar_cliente", lambda: criar_cliente(transport=transporte))


def gravar_cardinali_anterior(saida, quantidade, dia):
    coleta.salvar_csv([Imovel(codigo=i, fonte="cardinali", url="", tipo="", subtipo="", bairro="", total_mensal=1000.0,
                              coletado_em=dia) for i in range(quantidade)], saida)


def ler_csv(saida):
    with saida.open(encoding="utf-8", newline="") as arquivo:
        return list(csv.DictReader(arquivo))


def test_main_mantem_a_imobiliaria_que_falhou_com_a_coleta_anterior(tmp_path, cardinali_bloqueada, monkeypatch):
    hoje = coleta.datetime.now(coleta.FUSO_BRASILIA).date()
    dia_anterior = (hoje - coleta.timedelta(days=5)).isoformat()
    saida = tmp_path / "imoveis.csv"
    gravar_cardinali_anterior(saida, 3, dia_anterior)
    resumo = tmp_path / "resumo.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(resumo))

    assert rodar_main(tmp_path, saida) == coleta.SAIDA_PARCIAL

    linhas = ler_csv(saida)
    cardinali = [linha for linha in linhas if linha["fonte"] == "cardinali"]
    roca_hoje = [linha for linha in linhas if linha["fonte"] == "roca"]
    # A Cardinali continua, com a data em que foi vista de verdade; a Roca foi atualizada
    assert [(linha["codigo"], linha["coletado_em"], linha["total_mensal"]) for linha in cardinali] == [
        ("0", dia_anterior, "1000.0"), ("1", dia_anterior, "1000.0"), ("2", dia_anterior, "1000.0")]
    assert len(roca_hoje) == 4 and {linha["coletado_em"] for linha in roca_hoje} == {hoje.isoformat()}
    assert [linha["fonte"] for linha in linhas] == ["cardinali"] * 3 + ["roca"] * 4  # ordem de sempre
    assert f"Continuam os 3 imóveis da coleta de {dia_anterior}" in resumo.read_text(encoding="utf-8")


def test_main_descarta_coleta_anterior_velha_demais(tmp_path, cardinali_bloqueada):
    hoje = coleta.datetime.now(coleta.FUSO_BRASILIA).date()
    saida = tmp_path / "imoveis.csv"
    gravar_cardinali_anterior(saida, 3, (hoje - coleta.timedelta(days=coleta.MAX_DIAS_DADOS_ANTIGOS + 1)).isoformat())

    assert rodar_main(tmp_path, saida) == coleta.SAIDA_PARCIAL
    assert {linha["fonte"] for linha in ler_csv(saida)} == {"roca"}


def test_main_parcial_sem_coleta_anterior(tmp_path, cardinali_bloqueada):
    saida = tmp_path / "imoveis.csv"
    assert rodar_main(tmp_path, saida) == coleta.SAIDA_PARCIAL
    assert {linha["fonte"] for linha in ler_csv(saida)} == {"roca"}


def test_main_nao_grava_nada_se_todas_falharem(tmp_path, usar_site_falso, monkeypatch):
    usar_site_falso(**{"/alugar/Sao-Carlos/Apartamento?pag=1": "<html>layout novo</html>"})
    monkeypatch.setattr(roca, "URL_SITEMAP", "https://roca.com.br/sitemap-que-sumiu.xml")
    saida = tmp_path / "imoveis.csv"
    gravar_cardinali_anterior(saida, 3, "2026-11-18")
    conteudo_anterior = saida.read_text(encoding="utf-8")
    assert rodar_main(tmp_path, saida) == 1
    assert saida.read_text(encoding="utf-8") == conteudo_anterior
    assert (tmp_path / "falhas" / "cardinali_listagem.html").exists()  # o HTML da listagem continua guardado



def test_coleta_para_quando_o_site_bloqueia_no_meio(tmp_path):
    """Muitas falhas seguidas (site bloqueando): para logo, sem pedir as páginas que faltam."""
    pedidos = []

    class FonteFalsa:
        FONTE = "falsa"
        DOWNLOADS_SIMULTANEOS = 1

        @staticmethod
        def listar_urls(cliente):
            return [f"https://exemplo.com/{i}" for i in range(500)], 500

    def responder(request):
        pedidos.append(request)
        return httpx.Response(403)

    with criar_cliente(transport=httpx.MockTransport(responder)) as cliente:
        with pytest.raises(coleta.ColetaInterrompida, match="51 falhas depois de 51 de 500"):
            coletar(FonteFalsa, cliente)
    assert len(pedidos) == 51  # limite: 10% de 500
