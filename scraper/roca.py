"""Imóveis para alugar em São Carlos no site da Roca Imóveis (roca.com.br).

O site é renderizado no servidor, então não precisa de navegador: basta baixar o HTML.
1. O sitemap lista todos os imóveis, com links como
   /imovel/locacao/apartamentos/sao-carlos/jardim-paraiso/61376
2. A página de cada imóvel traz os valores, as características e um JSON-LD (schema.org).

Até novembro de 2026 o site tinha uma busca em JSON (/api/solr/search/) que trazia tudo em
uns 12 pedidos. O site novo não tem mais essa busca, e a listagem só pagina com ?page=, que o
robots.txt pede para não seguir: por isso é uma página por imóvel, como na Cardinali (com
gzip, uns 45 KB cada), uma de cada vez e com um intervalo entre elas.
"""
import json
import logging
import re
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from scraper.conversao import normalizar_texto, para_inteiro, para_numero
from scraper.download import baixar
from scraper.modelo import Imovel

log = logging.getLogger(__name__)

FONTE = "roca"
SITE = "https://roca.com.br"
URL_SITEMAP = f"{SITE}/sitemaps/propertys.xml"
CIDADE = "sao-carlos"
# O site da Roca (atrás da Cloudflare) começa a recusar os pedidos (HTTP 429/520) quando eles vêm
# rápido: com 4 em paralelo, depois de ~60 páginas. Um por vez, com folga: ~30 min por dia
DOWNLOADS_SIMULTANEOS = 1
INTERVALO_S = 1.2
# Categoria no link -> tipo do imóvel (os mesmos tipos da Cardinali; comerciais e terrenos ficam de fora)
TIPOS = {"apartamentos": "Apartamento", "casas": "Casa"}

RE_LINK = re.compile(rf"^{re.escape(SITE)}/imovel/(?:locacao|venda-e-locacao)/(?P<categoria>[a-z-]+)/"
                     rf"(?P<cidade>[a-z-]+)/[^/]+/(?P<codigo>\d+)$")
NAMESPACE_SITEMAP = "{http://www.sitemaps.org/schemas/sitemap/0.9}"

# O site novo não diz o subtipo em nenhum campo, só no título do anúncio ("Kitnet para alugar
# no Centro...", "Casa Comercial para alugar..."). Procurado nesta ordem; sem nenhum, "Padrão"
SUBTIPOS_NO_TITULO = [
    (r"kit ?net|kitchnet|kitchenette|kitinete|quitinete", "Kitnet"),
    (r"studio|estudio", "Studio"),
    (r"flat", "Flat"),
    (r"comercia(?:l|is)", "Comercial"),
    (r"cobertura", "Cobertura"),
    (r"sobrado", "Sobrado"),
    (r"edicula", "Edícula"),
    (r"chacara", "Chácara"),
    (r"duplex", "Duplex"),
    (r"garden", "Garden"),
    (r"alto padrao", "Alto Padrão"),
]

# Rótulo no quadro de valores (normalizado) -> campo do Imovel
ROTULOS_VALORES = {"condominio": "condominio", "iptu mensal": "iptu", "iptu": "iptu", "total mensal": "total_mensal"}

# Rótulo no quadro de características (normalizado, sem o plural) -> (campo do Imovel, conversor)
CARACTERISTICAS = {
    "quarto": ("dormitorios", para_inteiro),
    "suite": ("suites", para_inteiro),
    "banheiro": ("banheiros", para_inteiro),
    "vaga": ("vagas", para_inteiro),
    "area util": ("area_util_m2", para_numero),
    "area construida": ("area_construida_m2", para_numero),
    "area total": ("area_total_m2", para_numero),
}


class ErroDeExtracao(Exception):
    """A página não está no formato esperado (provavelmente o site mudou).

    O texto recebido vai junto em `html`, para ser salvo e investigado (como na Cardinali).
    """

    def __init__(self, mensagem: str, html: str | None = None):
        super().__init__(mensagem)
        self.html = html


def listar_imoveis(xml: str) -> dict[int, str]:
    """Os apartamentos e casas para alugar em São Carlos que estão no sitemap: código -> link."""
    imoveis = {}
    for loc in ElementTree.fromstring(xml).iter(f"{NAMESPACE_SITEMAP}loc"):
        achado = RE_LINK.match((loc.text or "").strip())
        if achado and achado["cidade"] == CIDADE and achado["categoria"] in TIPOS:
            imoveis[int(achado["codigo"])] = achado.group(0)
    return imoveis


def listar_urls(cliente) -> tuple[list[str], int]:
    """Os links de todos os imóveis a coletar, e quantos o sitemap tem."""
    sitemap = baixar(cliente, URL_SITEMAP)
    links = listar_imoveis(sitemap)
    if not links:
        raise ErroDeExtracao("sitemap da Roca sem imóveis de São Carlos para alugar: o site mudou?", html=sitemap)
    return list(links.values()), len(links)


def subtipo_do_titulo(titulo: str) -> str:
    texto = normalizar_texto(titulo)
    return next((subtipo for padrao, subtipo in SUBTIPOS_NO_TITULO if re.search(rf"\b(?:{padrao})\b", texto)),
                "Padrão")


def extrair_imovel(html: str, url: str, coletado_em: str | None = None) -> Imovel:
    """Lê a página de um imóvel e devolve no formato comum (scraper/modelo.py)."""
    achado = RE_LINK.match(url)
    if not achado:
        raise ErroDeExtracao(f"link fora do formato esperado: {url}")
    soup = BeautifulSoup(html, "lxml")
    titulo_h1 = soup.find(id="property-header-title")
    valores = soup.find("section", attrs={"aria-label": re.compile(r"^Valores do im")})
    if titulo_h1 is None or valores is None:
        raise ErroDeExtracao("página sem título ou sem o quadro de valores: o site mudou?", html=html)

    titulo = titulo_h1.get_text(" ", strip=True)
    subtipo = subtipo_do_titulo(titulo)
    imovel = Imovel(
        codigo=int(achado["codigo"]),
        fonte=FONTE,
        url=url,
        tipo=TIPOS[achado["categoria"]],
        subtipo=subtipo,
        bairro=_bairro(soup, html),
        titulo=titulo,
        # Casas comerciais são para negócio: o dashboard deixa de fora, como na Cardinali
        finalidade="Comercial" if subtipo == "Comercial" else "Residencial",
        situacao=_situacao(titulo_h1),
        coletado_em=coletado_em,
    )
    _ler_valores(valores, imovel)
    _ler_caracteristicas(soup, imovel)
    imovel.foto_url = _foto(soup)
    return imovel


def _bairro(soup: BeautifulSoup, html: str) -> str:
    """O bairro vem da trilha de navegação (Início / Alugar / Bairro / código)."""
    trilha = soup.find("nav", attrs={"aria-label": re.compile("navega")})
    # /alugar/<bairro>-sao-carlos-sp, ou /imoveis/... nos que também estão à venda
    link = trilha.find("a", href=re.compile(r"^/(?:alugar|imoveis)/[^/]+-sp$")) if trilha else None
    if link is None:
        raise ErroDeExtracao("página sem o bairro na trilha de navegação: o site mudou?", html=html)
    bairro = link.get_text(" ", strip=True)
    return bairro.title() if bairro.isupper() else bairro  # o site às vezes escreve "CENTRO"


def _situacao(titulo_h1) -> str:
    """Pelas etiquetas acima do título: "Locação", "Disponível em breve", "Reservado"..."""
    etiquetas = titulo_h1.find_previous_sibling("ul")
    textos = [normalizar_texto(item.get_text(" ", strip=True)) for item in etiquetas.find_all("li")] if etiquetas else []
    if any(texto.startswith("reservad") for texto in textos):
        return "RESERVADO"
    if any(texto.startswith("disponivel em breve") for texto in textos):
        return "DISPONÍVEL EM BREVE"
    return "DISPONÍVEL"


def _ler_valores(quadro, imovel: Imovel) -> None:
    """Aluguel ("R$ 1.280 Sem desconto de pontualidade: R$ 1.536" ou "Valor sob consulta"), condomínio,
    IPTU e total. Como na Cardinali: `aluguel` é o valor cheio e `aluguel_bonificado` o com desconto."""
    for rotulo in quadro.find_all("dt"):
        valor = rotulo.find_next_sibling("dd")
        if valor is None:
            continue
        chave, texto = normalizar_texto(rotulo.get_text(" ", strip=True)), valor.get_text(" ", strip=True)
        if chave == "aluguel":
            sem_desconto = re.search(r"sem desconto[^:]*:\s*(R\$\s*[\d.,]+)", texto, re.IGNORECASE)
            if sem_desconto:
                imovel.aluguel = para_numero(sem_desconto.group(1))
                imovel.aluguel_bonificado = para_numero(texto[:sem_desconto.start()])
            else:
                imovel.aluguel = para_numero(texto)  # "Valor sob consulta" vira None
        elif chave in ROTULOS_VALORES:
            setattr(imovel, ROTULOS_VALORES[chave], para_numero(texto))
    a_pagar = imovel.aluguel_bonificado or imovel.aluguel
    if a_pagar is None:
        imovel.total_mensal = None  # sem aluguel ("sob consulta"), sem total
    elif imovel.total_mensal is None:
        imovel.total_mensal = round(a_pagar + (imovel.condominio or 0) + (imovel.iptu or 0), 2)


def _ler_caracteristicas(soup: BeautifulSoup, imovel: Imovel) -> None:
    """Lista "40 m² Área útil", "1 Quarto", "2 Banheiros"... embaixo do título Características."""
    titulo = soup.find(lambda tag: tag.name in ("h2", "h3") and tag.get_text(strip=True) == "Características")
    lista = titulo.find_next("ul") if titulo else None
    for item in lista.find_all("li") if lista else []:
        partes = [parte.get_text(" ", strip=True) for parte in item.find_all("span", recursive=True)
                  if not parte.find("span")]
        if len(partes) < 2:
            continue
        rotulo = re.sub(r"s$", "", normalizar_texto(partes[-1]))
        if rotulo in CARACTERISTICAS:
            campo, converter = CARACTERISTICAS[rotulo]
            setattr(imovel, campo, converter(partes[-2]))


def _foto(soup: BeautifulSoup) -> str | None:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            dados = json.loads(script.string or "")
        except ValueError:
            continue
        if isinstance(dados, dict) and dados.get("@type") == "RealEstateListing":
            foto = dados.get("image")
            return foto[0] if isinstance(foto, list) and foto else foto or None
    return None
