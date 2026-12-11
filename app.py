# -*- coding: utf-8 -*-
"""
Sistema de Vendas e Estoque do Mercadinho — versão web com Flask.

Principais recursos:
- Cadastro, edição, exclusão e venda de produtos.
- Registro da forma de pagamento em cada venda.
- Relatório de vendas com pagamento.
- Fechamento de caixa por forma de pagamento.
- Abertura e fechamento de caixa com conferência do dinheiro.
- Estatísticas com gráficos (Chart.js).
- Tela de atendimento com carrinho de compras (um cliente por vez).

O sistema usa o mesmo banco SQLite (mercadinho.db). As tabelas são criadas
se não existirem, e a coluna de forma de pagamento é adicionada
automaticamente em bancos antigos, sem apagar nenhum dado.

Como executar:
    pip install flask
    python app.py
    Abrir http://127.0.0.1:5000 no navegador
"""
import os
import sys

# ==========================================
# ESCOLHA AUTOMÁTICA DO AMBIENTE
# ==========================================

pasta_config = os.path.join(os.path.dirname(__file__), 'config')

if os.path.exists(os.path.join(pasta_config, 'dev.py')):
    from config.dev import *
    print("🟢 AMBIENTE: DESENVOLVIMENTO")
elif os.path.exists(os.path.join(pasta_config, 'teste.py')):
    from config.teste import *
    print("🟡 AMBIENTE: TESTE")
else:
    from config.producao import *
    print("🔴 AMBIENTE: PRODUÇÃO")

# ==========================================
# ==========================================
import math
import re
import secrets
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import (
    Flask,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash


# ============================================================
# 1. CONFIGURAÇÃO GERAL
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
BANCO_DADOS = Path(DATABASE) if DATABASE else BASE_DIR / "banco" / "mercadinho.db"

# Produtos com essa quantidade ou menos entram no alerta de estoque.
ESTOQUE_BAIXO = 5

# Formas de pagamento aceitas pelo sistema.
FORMAS_PAGAMENTO = (
    "Dinheiro",
    "Pix",
    "Cartão Crédito",
    "Cartão Débito",
)

# Forma usada para vendas antigas, registradas antes dessa melhoria.
FORMA_NAO_INFORMADA = "Não informado"

# Venda fiado: só existe no Atendimento. Ela não é dinheiro recebido no
# dia da venda; vira recebimento apenas quando é marcada como paga.
FORMA_FIADO = "Fiado"
FORMAS_PAGAMENTO_ATENDIMENTO = FORMAS_PAGAMENTO + (FORMA_FIADO,)
ACRESCIMO_FIADO = 1.30  # fiado soma 30% ao total (R$ 30 -> R$ 39)

# Chave da sessão onde o carrinho do atendimento fica guardado.
CARRINHO_CHAVE = "carrinho"

# Ícones e cores ajudam a manter o padrão visual nas páginas e nos gráficos.
ICONES_PAGAMENTO = {
    "Dinheiro": "💵",
    "Pix": "⚡",
    "Cartão Crédito": "💳",
    "Cartão Débito": "💳",
    "Fiado": "📒",
    "Não informado": "❔",
}

CORES_PAGAMENTO = {
    "Dinheiro": "#16a34a",
    "Pix": "#0d9488",
    "Cartão Crédito": "#7c3aed",
    "Cartão Débito": "#f97316",
    "Fiado": "#b45309",
    "Não informado": "#94a3b8",
}

# ============================================================
# CONFIGURAÇÕES DO SISTEMA (personalize para o cliente)
# ============================================================

# Identidade do sistema (quem desenvolveu)
# Os valores vêm de config/producao.py (ou dev.py / teste.py) quando definidos;
# aqui ficam só os padrões, para não sobrescrever a config do cliente.
NOME_SISTEMA = globals().get("NOME_SISTEMA", "VendaFácil")
SLOGAN_SISTEMA = globals().get("SLOGAN_SISTEMA", "Seu sistema de vendas simples e rápido")
DESENVOLVIDO_POR = globals().get("DESENVOLVIDO_POR", "[Seu Nome]")

# Dados do cliente (aparecem no cabeçalho de todas as páginas)
NOME_EMPRESA = globals().get("NOME_EMPRESA", "CONVENIÊNCIA M.M")
LOGO_EMPRESA = globals().get("LOGO_EMPRESA", "logo.png")  # deixar vazio para usar o ícone 🏪

# Ícone usado quando LOGO_EMPRESA está vazio.
ICONE_EMPRESA = "🏪" if not LOGO_EMPRESA else None

app = Flask(__name__)

# Sessão fica aberta durante o turno (até 12 horas) e o cookie não é
# acessível por JavaScript da página.
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


def _obter_chave_sessao():
    """
    Chave que assina o cookie de login/sessão.

    Usa SECRET_KEY do ambiente quando existir. Senão, gera uma chave
    aleatória uma única vez e guarda em arquivo local ao lado do banco
    (banco/.secret_key), fora do Git. Assim a sessão continua válida
    ao reiniciar o sistema, sem segredo fixo no código.
    """
    chave_ambiente = os.environ.get("SECRET_KEY")
    if chave_ambiente:
        return chave_ambiente
    try:
        BANCO_DADOS.parent.mkdir(parents=True, exist_ok=True)
        arquivo = BANCO_DADOS.parent / ".secret_key"
        if arquivo.exists():
            chave = arquivo.read_text(encoding="utf-8").strip()
            if len(chave) >= 32:
                return chave
        chave = secrets.token_hex(32)
        arquivo.write_text(chave, encoding="utf-8")
        try:
            arquivo.chmod(0o600)
        except OSError:
            pass
        return chave
    except OSError:
        # Sem conseguir gravar (pasta somente leitura), usa chave da
        # execução atual: o login funciona, mas pede senha ao reiniciar.
        return secrets.token_hex(32)


app.secret_key = _obter_chave_sessao()

# Perfis de acesso. A dona é "admin"; os demais são "funcionario".
PERFIL_ADMIN = "admin"
PERFIL_FUNCIONARIO = "funcionario"
PERFIS = (PERFIL_ADMIN, PERFIL_FUNCIONARIO)
ROTULOS_PERFIL = {PERFIL_ADMIN: "Administradora", PERFIL_FUNCIONARIO: "Funcionário"}


# ============================================================
# 2. CONEXÃO COM O BANCO
# ============================================================

def obter_conexao():
    """
    Retorna a conexão SQLite da requisição atual.

    A conexão é guardada em 'g' e fechada automaticamente no final da
    requisição. O row_factory permite acessar colunas pelo nome.
    """
    if "banco" not in g:
        conexao = sqlite3.connect(BANCO_DADOS)
        conexao.row_factory = sqlite3.Row
        conexao.execute("PRAGMA foreign_keys = ON")
        g.banco = conexao

    return g.banco


@app.teardown_appcontext
def fechar_conexao(erro=None):
    """Fecha a conexão com o banco ao final de cada requisição."""
    conexao = g.pop("banco", None)
    if conexao is not None:
        conexao.close()


def preparar_banco():
    """
    Cria as tabelas que não existem e aplica a migração da coluna
    forma_pagamento em bancos criados pela versão anterior.

    Nenhum dado é apagado: as vendas antigas recebem 'Não informado'.
    """
    BANCO_DADOS.parent.mkdir(parents=True, exist_ok=True)
    conexao = obter_conexao()

    conexao.executescript(
        """
        CREATE TABLE IF NOT EXISTS usuarios (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            nome            TEXT    NOT NULL,
            usuario         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
            senha_hash      TEXT    NOT NULL,
            perfil          TEXT    NOT NULL DEFAULT 'funcionario'
                            CHECK (perfil IN ('admin', 'funcionario')),
            ativo           INTEGER NOT NULL DEFAULT 1 CHECK (ativo IN (0, 1)),
            criado_em       TEXT    NOT NULL,
            atualizado_em   TEXT,
            ultimo_login_em TEXT
        );

        CREATE TABLE IF NOT EXISTS produtos (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            nome        TEXT    NOT NULL,
            codigo_barras TEXT,
            preco_custo REAL    NOT NULL CHECK (preco_custo >= 0),
            preco_venda REAL    NOT NULL CHECK (preco_venda >= 0),
            quantidade  INTEGER NOT NULL DEFAULT 0 CHECK (quantidade >= 0),
            -- NOVO: campos opcionais de validade e nota fiscal.
            data_validade DATE,
            numero_nota   TEXT
        );

        CREATE TABLE IF NOT EXISTS vendas (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            data            TEXT    NOT NULL,
            produto_id      INTEGER NOT NULL,
            quantidade      INTEGER NOT NULL CHECK (quantidade > 0),
            valor_total     REAL    NOT NULL CHECK (valor_total >= 0),
            forma_pagamento TEXT    NOT NULL DEFAULT 'Não informado',
            grupo_id        TEXT,
            fiado_nome              TEXT,
            fiado_pago_em           TEXT,
            fiado_forma_pagamento   TEXT,
            FOREIGN KEY (produto_id) REFERENCES produtos(id) ON DELETE RESTRICT
        );

        CREATE INDEX IF NOT EXISTS idx_vendas_data ON vendas(data DESC);

        CREATE TABLE IF NOT EXISTS caixas (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            aberto_em         TEXT    NOT NULL,
            valor_inicial     REAL    NOT NULL DEFAULT 0 CHECK (valor_inicial >= 0),
            fechado_em        TEXT,
            valor_contado     REAL,
            total_vendas      REAL    NOT NULL DEFAULT 0,
            total_dinheiro    REAL    NOT NULL DEFAULT 0,
            quantidade_vendas INTEGER NOT NULL DEFAULT 0,
            diferenca         REAL,
            observacao        TEXT,
            operador          TEXT,
            status            TEXT    NOT NULL DEFAULT 'aberto'
        );

        -- Garante que só exista um caixa aberto por vez.
        CREATE UNIQUE INDEX IF NOT EXISTS idx_caixas_aberto
            ON caixas(status) WHERE status = 'aberto';
        """
    )

    # Migração para bancos antigos, que ainda não têm a coluna.
    colunas = [
        linha["name"] for linha in conexao.execute("PRAGMA table_info(vendas)")
    ]
    if "forma_pagamento" not in colunas:
        conexao.execute(
            """
            ALTER TABLE vendas
            ADD COLUMN forma_pagamento TEXT NOT NULL DEFAULT 'Não informado'
            """
        )

    # grupo_id une os itens de um mesmo atendimento em uma única venda.
    # Vendas antigas ficam com grupo_id NULL e são tratadas como vendas
    # individuais (cada linha antiga continua sendo uma venda).
    if "grupo_id" not in colunas:
        conexao.execute("ALTER TABLE vendas ADD COLUMN grupo_id TEXT")

    conexao.execute(
        "CREATE INDEX IF NOT EXISTS idx_vendas_grupo ON vendas(grupo_id)"
    )

    # Migração da venda fiado em bancos antigos: nome de quem comprou
    # fiado e, quando pagar, a data e a forma do pagamento. As vendas
    # antigas ficam com esses campos nulos, sem apagar nenhum dado.
    for coluna_fiado in (
        "fiado_nome",
        "fiado_pago_em",
        "fiado_forma_pagamento",
    ):
        if coluna_fiado not in colunas:
            conexao.execute(
                f"ALTER TABLE vendas ADD COLUMN {coluna_fiado} TEXT"
            )

    conexao.execute(
        "CREATE INDEX IF NOT EXISTS idx_vendas_fiado "
        "ON vendas(forma_pagamento, fiado_pago_em)"
    )

    # Migração para bancos antigos da tabela de produtos.
    colunas_produtos = [
        linha["name"] for linha in conexao.execute("PRAGMA table_info(produtos)")
    ]
    if "codigo_barras" not in colunas_produtos:
        conexao.execute("ALTER TABLE produtos ADD COLUMN codigo_barras TEXT")

    # NOVO: migração dos campos de validade e nota fiscal em bancos antigos.
    # Os dois são opcionais (podem ficar nulos), então nenhum dado é perdido.
    if "data_validade" not in colunas_produtos:
        conexao.execute("ALTER TABLE produtos ADD COLUMN data_validade DATE")
    if "numero_nota" not in colunas_produtos:
        conexao.execute("ALTER TABLE produtos ADD COLUMN numero_nota TEXT")

    conexao.execute(
        "CREATE INDEX IF NOT EXISTS idx_produtos_codigo_barras "
        "ON produtos(codigo_barras)"
    )

    # Quem registrou a venda e quem recebeu o fiado (login). Vendas
    # antigas ficam com esses campos nulos, sem apagar nenhum dado.
    for coluna_venda in ("operador", "fiado_pago_por"):
        if coluna_venda not in colunas:
            conexao.execute(
                f"ALTER TABLE vendas ADD COLUMN {coluna_venda} TEXT"
            )

    # Migração para bancos antigos da tabela de caixas.
    colunas_caixas = [
        linha["name"] for linha in conexao.execute("PRAGMA table_info(caixas)")
    ]
    if "operador" not in colunas_caixas:
        conexao.execute("ALTER TABLE caixas ADD COLUMN operador TEXT")
    # usuario_id liga o caixa a quem abriu (troca de turno). Caixas
    # antigos ficam nulos e são tratados como legado, sem travar a loja.
    if "usuario_id" not in colunas_caixas:
        conexao.execute("ALTER TABLE caixas ADD COLUMN usuario_id INTEGER")
    if "fechado_por" not in colunas_caixas:
        conexao.execute("ALTER TABLE caixas ADD COLUMN fechado_por TEXT")

    conexao.commit()


# ============================================================
# 3. VARIÁVEIS E FILTROS DISPONÍVEIS NOS TEMPLATES
# ============================================================

@app.context_processor
def injetar_variaveis_globais():
    """Deixa formas de pagamento, ícones, cores e dados do cliente disponíveis em todo template."""
    return {
        "formas_pagamento": FORMAS_PAGAMENTO,
        "formas_pagamento_atendimento": FORMAS_PAGAMENTO_ATENDIMENTO,
        "icones_pagamento": ICONES_PAGAMENTO,
        "cores_pagamento": CORES_PAGAMENTO,
        "nome_sistema": NOME_SISTEMA,
        "slogan_sistema": SLOGAN_SISTEMA,
        "desenvolvido_por": DESENVOLVIDO_POR,
        "nome_empresa": NOME_EMPRESA,
        "logo_empresa": LOGO_EMPRESA,
        "icone_empresa": ICONE_EMPRESA if not LOGO_EMPRESA else None,
        # NOVO: quantidade de produtos vencendo em até 15 dias (aviso global).
        "produtos_vencendo": contar_produtos_vencendo(),
        "usuario_atual": usuario_atual(),
        "eh_admin": bool(usuario_atual() and usuario_atual()["perfil"] == PERFIL_ADMIN),
        "rotulos_perfil": ROTULOS_PERFIL,
    }


@app.template_filter("moeda")
def filtro_moeda(valor):
    """Formata números no padrão brasileiro: R$ 1.234,56."""
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        numero = 0.0

    texto = f"{numero:,.2f}"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


@app.template_filter("data_br")
def filtro_data(valor):
    """Converte AAAA-MM-DD HH:MM:SS em DD/MM/AAAA HH:MM."""
    try:
        data = datetime.strptime(valor, "%Y-%m-%d %H:%M:%S")
        return data.strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return str(valor)


# NOVO: formata a data de validade (AAAA-MM-DD) para DD/MM/AAAA.
@app.template_filter("data_validade_br")
def filtro_data_validade(valor):
    if not valor:
        return ""
    if isinstance(valor, (datetime, date)):
        return valor.strftime("%d/%m/%Y")
    try:
        return datetime.strptime(str(valor), "%Y-%m-%d").strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return str(valor)


# ============================================================
# 4. FUNÇÕES AUXILIARES
# ============================================================

def validar_formulario_produto(form):
    """
    Valida os campos de cadastro/edição.

    Retorna uma tupla (valores, erros):
    - valores: dados convertidos para os tipos corretos.
    - erros: lista de mensagens para mostrar ao usuário.
    """
    valores = {}
    erros = []

    nome = form.get("nome", "").strip()
    if not nome:
        erros.append("Informe o nome do produto.")
    elif len(nome) > 100:
        erros.append("O nome do produto deve ter no máximo 100 caracteres.")
    valores["nome"] = nome

    # Código de barras é opcional: permite cadastrar sem leitor.
    codigo_barras = form.get("codigo_barras", "").strip()
    if len(codigo_barras) > 100:
        erros.append("O código de barras deve ter no máximo 100 caracteres.")
    valores["codigo_barras"] = codigo_barras or None

    # Preços: aceitam vírgula ou ponto como separador decimal.
    try:
        preco_custo = float(form.get("preco_custo", "").replace(",", "."))
        if not math.isfinite(preco_custo) or preco_custo < 0:
            raise ValueError
        valores["preco_custo"] = preco_custo
    except ValueError:
        erros.append("Informe um preço de custo válido (maior ou igual a zero).")

    try:
        preco_venda = float(form.get("preco_venda", "").replace(",", "."))
        if not math.isfinite(preco_venda) or preco_venda < 0:
            raise ValueError
        valores["preco_venda"] = preco_venda
    except ValueError:
        erros.append("Informe um preço de venda válido (maior ou igual a zero).")

    try:
        quantidade = int(form.get("quantidade", ""))
        if quantidade < 0:
            raise ValueError
        valores["quantidade"] = quantidade
    except ValueError:
        erros.append("Informe uma quantidade inteira maior ou igual a zero.")

    # NOVO: data de validade é opcional (formato do <input type="date">).
    data_validade = form.get("data_validade", "").strip()
    if data_validade:
        try:
            datetime.strptime(data_validade, "%Y-%m-%d")
        except ValueError:
            erros.append("Informe uma data de validade válida.")
    valores["data_validade"] = data_validade or None

    # NOVO: número da nota fiscal é opcional.
    numero_nota = form.get("numero_nota", "").strip()
    if len(numero_nota) > 100:
        erros.append("O número da nota fiscal deve ter no máximo 100 caracteres.")
    valores["numero_nota"] = numero_nota or None

    return valores, erros


def _montar_resumo_pagamento(registros):
    """
    Transforma o resultado agrupado por forma de pagamento em uma lista
    com todas as formas conhecidas, inclusive as que ainda não têm vendas.
    """
    resultado = {
        forma: {"forma": forma, "quantidade": 0, "total": 0.0}
        for forma in FORMAS_PAGAMENTO
    }
    resultado[FORMA_NAO_INFORMADA] = {
        "forma": FORMA_NAO_INFORMADA,
        "quantidade": 0,
        "total": 0.0,
    }

    for registro in registros:
        forma = registro["forma_pagamento"] or FORMA_NAO_INFORMADA
        if forma not in resultado:
            resultado[forma] = {"forma": forma, "quantidade": 0, "total": 0.0}

        resultado[forma]["quantidade"] += registro["quantidade"]
        resultado[forma]["total"] += registro["total"]

    return list(resultado.values())


# Recebimentos são o que realmente entrou no caixa:
# - venda normal entra no dia da venda, na forma escolhida;
# - venda fiado em aberto não entra; quando é marcada como paga, entra
#   no dia do pagamento, na forma escolhida ao pagar (Dinheiro/Pix/Cartão).
SQL_RECEBIMENTOS = """
    (
        SELECT data AS data_recebimento, forma_pagamento, valor_total,
               grupo_id, id
        FROM vendas
        WHERE forma_pagamento <> 'Fiado'
        UNION ALL
        SELECT fiado_pago_em AS data_recebimento,
               fiado_forma_pagamento AS forma_pagamento,
               valor_total, grupo_id, id
        FROM vendas
        WHERE forma_pagamento = 'Fiado'
          AND fiado_pago_em IS NOT NULL
          AND fiado_forma_pagamento IS NOT NULL
    )
"""


def obter_total_fiado_receber():
    """Total dos fiados ainda em aberto (a receber, fora do caixa)."""
    conexao = obter_conexao()
    linha = conexao.execute(
        """
        SELECT COALESCE(SUM(valor_total), 0) AS total
        FROM vendas
        WHERE forma_pagamento = 'Fiado' AND fiado_pago_em IS NULL
        """
    ).fetchone()
    return round(linha["total"], 2)


def obter_totais_por_pagamento(data_inicio=None, data_fim=None):
    """
    Retorna os totais agrupados por forma de pagamento.

    Se data_inicio/data_fim forem informados, considera apenas as vendas
    daquele intervalo. Caso contrário, soma todo o histórico.
    """
    conexao = obter_conexao()

    where = ""
    params = []
    if data_inicio is not None or data_fim is not None:
        di = data_inicio if data_inicio is not None else data_fim
        df = data_fim if data_fim is not None else data_inicio
        where = "WHERE date(data_recebimento) BETWEEN ? AND ?"
        params = [di.strftime("%Y-%m-%d"), df.strftime("%Y-%m-%d")]

    registros = conexao.execute(
        f"""
        SELECT forma_pagamento,
               COUNT(DISTINCT COALESCE(grupo_id, 'antiga-' || id))
                   AS quantidade,
               COALESCE(SUM(valor_total), 0) AS total
        FROM {SQL_RECEBIMENTOS} AS recebimentos
        {where}
        GROUP BY forma_pagamento
        """,
        params,
    ).fetchall()

    return _montar_resumo_pagamento(registros)


def obter_caixa_aberto():
    """Retorna o caixa aberto no momento, ou None se não houver."""
    conexao = obter_conexao()
    return conexao.execute(
        """
        SELECT id, aberto_em, valor_inicial, operador, usuario_id, fechado_por
        FROM caixas
        WHERE status = 'aberto'
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()


def obter_resumo_pagamento_caixa(aberto_em, fechado_em=None):
    """
    Totais recebidos por forma de pagamento durante um caixa.

    Fiado em aberto fica fora; fiado pago durante o caixa entra na
    forma escolhida no pagamento.

    O caixa é delimitado por data e hora (não apenas por dia), então dois
    caixas abertos no mesmo dia não misturam as vendas.
    """
    conexao = obter_conexao()

    sql = f"""
        SELECT forma_pagamento,
               COUNT(DISTINCT COALESCE(grupo_id, 'antiga-' || id))
                   AS quantidade,
               COALESCE(SUM(valor_total), 0) AS total
        FROM {SQL_RECEBIMENTOS} AS recebimentos
        WHERE data_recebimento >= ?
    """
    params = [aberto_em]

    if fechado_em is not None:
        sql += " AND data_recebimento <= ?"
        params.append(fechado_em)

    sql += " GROUP BY forma_pagamento"

    registros = conexao.execute(sql, params).fetchall()
    return _montar_resumo_pagamento(registros)


def obter_total_periodo(data_inicio):
    """Soma recebimentos desde uma data (AAAA-MM-DD), inclusive."""
    conexao = obter_conexao()
    return conexao.execute(
        f"""
        SELECT COUNT(DISTINCT COALESCE(grupo_id, 'antiga-' || id))
                   AS quantidade,
               COALESCE(SUM(valor_total), 0) AS total
        FROM {SQL_RECEBIMENTOS} AS recebimentos
        WHERE date(data_recebimento) >= ?
        """,
        (data_inicio,),
    ).fetchone()


def resolver_periodo(periodo=None, data_de=None, data_ate=None):
    """
    Interpreta os parâmetros de filtro de data da URL e devolve:
    - data_inicio, data_fim: datas (date) do intervalo, ou None para "todo".
    - periodo_ativo: chave do período selecionado.
    - descricao: texto amigável do intervalo.
    - de_input, ate_input: valores para preencher os campos do formulário.
    """
    hoje = datetime.now().date()

    periodos_rapidos = {
        "hoje": (hoje, hoje),
        "3dias": (hoje - timedelta(days=2), hoje),
        "7dias": (hoje - timedelta(days=6), hoje),
        "mes": (hoje.replace(day=1), hoje),
        "todos": (None, None),
    }

    periodo = (periodo or "").strip().lower()
    data_de = (data_de or "").strip()
    data_ate = (data_ate or "").strip()

    if periodo in periodos_rapidos:
        data_inicio, data_fim = periodos_rapidos[periodo]
    else:
        # Tenta interpretar datas personalizadas.
        d_ini = None
        d_fim = None
        try:
            if data_de:
                d_ini = datetime.strptime(data_de, "%Y-%m-%d").date()
        except ValueError:
            d_ini = None
        try:
            if data_ate:
                d_fim = datetime.strptime(data_ate, "%Y-%m-%d").date()
        except ValueError:
            d_fim = None

        if d_ini is not None or d_fim is not None:
            if d_ini is None:
                d_ini = d_fim
            if d_fim is None:
                d_fim = d_ini
            if d_ini > d_fim:
                d_ini, d_fim = d_fim, d_ini
            data_inicio, data_fim = d_ini, d_fim
            periodo = "personalizado"
        else:
            data_inicio, data_fim = None, None
            periodo = "todos"

    if data_inicio is None:
        descricao = "Todo o histórico"
    else:
        descricao = (
            f"{data_inicio.strftime('%d/%m/%Y')} até "
            f"{data_fim.strftime('%d/%m/%Y')}"
        )

    return {
        "inicio": data_inicio,
        "fim": data_fim,
        "periodo": periodo,
        "descricao": descricao,
        "de_input": data_de if data_de else (
            data_inicio.strftime("%Y-%m-%d") if data_inicio else ""
        ),
        "ate_input": data_ate if data_ate else (
            data_fim.strftime("%Y-%m-%d") if data_fim else ""
        ),
    }


def montar_filtro_sql(periodo_info, coluna="data"):
    """
    Monta a cláusula WHERE (sem a palavra WHERE) e a lista de parâmetros
    para filtrar por intervalo de datas. Retorna ('', []) quando não há filtro.
    """
    inicio = periodo_info["inicio"]
    fim = periodo_info["fim"]

    if inicio is None and fim is None:
        return "", []

    if inicio is None:
        inicio = fim
    if fim is None:
        fim = inicio

    return (
        f"date({coluna}) BETWEEN ? AND ?",
        [inicio.strftime("%Y-%m-%d"), fim.strftime("%Y-%m-%d")],
    )


# ------------------------------------------------------------
# Carrinho de compras (tela de atendimento)
# ------------------------------------------------------------

def ler_carrinho():
    """
    Lê o carrinho guardado na sessão do navegador.

    O carrinho é uma lista de dicionários no formato:
        [{"produto_id": 1, "quantidade": 2}, ...]

    Guardar apenas o ID e a quantidade mantém o cookie pequeno. Os nomes
    e os preços são sempre lidos do banco, evitando dados desatualizados.
    """
    dados = session.get(CARRINHO_CHAVE)
    if not isinstance(dados, list):
        return []

    carrinho = []
    for item in dados:
        try:
            produto_id = int(item.get("produto_id"))
            quantidade = int(item.get("quantidade"))
        except (TypeError, ValueError, AttributeError):
            continue

        if produto_id > 0 and quantidade > 0:
            carrinho.append(
                {"produto_id": produto_id, "quantidade": quantidade}
            )

    return carrinho


def gravar_carrinho(itens):
    """Salva o carrinho na sessão, ignorando quantidades zeradas."""
    carrinho = []
    for item in itens:
        quantidade = int(item.get("quantidade", 0))
        if quantidade > 0:
            carrinho.append(
                {
                    "produto_id": int(item["produto_id"]),
                    "quantidade": quantidade,
                }
            )

    session[CARRINHO_CHAVE] = carrinho
    session.modified = True


def montar_carrinho():
    """
    Junta o carrinho da sessão com os dados atuais dos produtos.

    Retorna (itens, total, quantidade_total). Se um produto foi removido
    ou ficou sem estoque, ele sai do carrinho automaticamente. Também
    limita a quantidade ao estoque disponível.
    """
    conexao = obter_conexao()

    itens = []
    carrinho_ajustado = []
    total = 0.0
    quantidade_total = 0

    for item in ler_carrinho():
        produto = conexao.execute(
            """
            SELECT id, nome, preco_venda, quantidade
            FROM produtos
            WHERE id = ?
            """,
            (item["produto_id"],),
        ).fetchone()

        if produto is None or produto["quantidade"] <= 0:
            continue

        quantidade = min(item["quantidade"], produto["quantidade"])
        if quantidade <= 0:
            continue

        subtotal = round(produto["preco_venda"] * quantidade, 2)

        itens.append(
            {
                "produto_id": produto["id"],
                "nome": produto["nome"],
                "preco_unitario": produto["preco_venda"],
                "quantidade": quantidade,
                "estoque": produto["quantidade"],
                "subtotal": subtotal,
            }
        )

        total = round(total + subtotal, 2)
        quantidade_total += quantidade
        carrinho_ajustado.append(
            {"produto_id": produto["id"], "quantidade": quantidade}
        )

    # Se o estoque mudou desde a última leitura, corrige a sessão.
    if carrinho_ajustado != ler_carrinho():
        gravar_carrinho(carrinho_ajustado)

    return itens, total, quantidade_total


def buscar_produto_por_codigo(codigo):
    """
    Procura um produto pelo código de barras, pelo ID numérico ou pelo nome.

    O leitor de código de barras envia o código seguido de Enter. Nesse
    caso, o valor recebido é comparado primeiro com a coluna
    codigo_barras; depois com o ID; por fim com o nome.
    """
    conexao = obter_conexao()
    codigo = codigo.strip()

    if not codigo:
        return None

    campos = """
        SELECT id, nome, codigo_barras, preco_venda, quantidade
        FROM produtos
    """

    # 1) Código de barras: busca exata (sem diferenciar maiúsculas).
    produto = conexao.execute(
        campos + " WHERE codigo_barras = ? COLLATE NOCASE LIMIT 1",
        (codigo,),
    ).fetchone()
    if produto is not None:
        return produto

    # 2) Código numérico: busca direta pelo ID.
    if codigo.isdigit():
        produto = conexao.execute(
            campos + " WHERE id = ?", (int(codigo),)
        ).fetchone()
        if produto is not None:
            return produto

    # 3) Nome exato, sem diferenciar maiúsculas/minúsculas.
    produto = conexao.execute(
        campos + " WHERE nome = ? COLLATE NOCASE ORDER BY id LIMIT 1",
        (codigo,),
    ).fetchone()
    if produto is not None:
        return produto

    # 4) Trecho do nome.
    produto = conexao.execute(
        campos + " WHERE nome LIKE ? COLLATE NOCASE ORDER BY nome LIMIT 1",
        (f"%{codigo}%",),
    ).fetchone()

    return produto


def obter_produtos_por_codigo_exata(codigo):
    """
    Produtos cujo código de barras é exatamente igual ao informado.

    Usado no fluxo de leitor: se houver mais de um, o operador escolhe.
    """
    conexao = obter_conexao()
    return conexao.execute(
        """
            SELECT id, nome, codigo_barras, preco_venda, quantidade
            FROM produtos
            WHERE UPPER(codigo_barras) = UPPER(?)
        """,
        (codigo.strip(),),
    ).fetchall()


def obter_resultados_busca(conexao, termo):
    """
    Busca manual: código parcial (LIKE) ou nome parcial (LIKE).

    Retorna lista de produtos únicos para exibição na tela.
    """
    por_codigo = conexao.execute(
        """
            SELECT id, nome, codigo_barras, preco_venda, quantidade
            FROM produtos
            WHERE UPPER(codigo_barras) LIKE UPPER(?)
        """,
        (f"%{termo}%",),
    ).fetchall()
    por_nome = conexao.execute(
        """
            SELECT id, nome, codigo_barras, preco_venda, quantidade
            FROM produtos
            WHERE UPPER(nome) LIKE UPPER(?)
        """,
        (f"%{termo}%",),
    ).fetchall()

    resultados = {}
    for produto in list(por_codigo) + list(por_nome):
        if produto["id"] in resultados:
            continue
        resultados[produto["id"]] = produto

    return list(resultados.values())


# ============================================================
# 4.1 LOGIN, USUÁRIOS E PERMISSÕES
# ============================================================
#
# Cada pessoa entra com seu login/senha e só mexe no que está
# liberado para o perfil dela. A conferência é feita no servidor
# (before_request), não só escondendo itens do menu.
#
# - admin (dona): tudo, incluindo produtos, relatórios e usuários.
# - funcionario: Atendimento, Vendas Fiado, consultar Estoque e
#   abrir/fechar o caixa do próprio turno.

# Rotas que só a administradora pode abrir, mesmo digitando o endereço.
ENDPOINTS_ADMIN = {
    "cadastrar",
    "editar_produto",
    "excluir_produto",
    "vender",  # venda avulsa antiga: funcionário vende pelo Atendimento
    "vendas",
    "venda_detalhe",
    "historico_caixa",
    "estatisticas",
    "usuarios",
    "usuario_redefinir_senha",
    "usuario_alternar_ativo",
}

# Rotas abertas sem login (arquivos estáticos também são liberados).
ENDPOINTS_PUBLICOS = {"login", "primeiro_acesso", "static"}

_PADRAO_USUARIO = re.compile(r"^[A-Za-z0-9._-]{3,30}$")


def existe_algum_usuario():
    """True quando já existe pelo menos um usuário cadastrado."""
    try:
        linha = obter_conexao().execute(
            "SELECT COUNT(*) AS total FROM usuarios"
        ).fetchone()
        return bool(linha and linha["total"])
    except sqlite3.Error:
        return False


def usuario_atual():
    """Usuário logado (ativo) desta sessão, ou None."""
    if "usuario_atual" in g:
        return g.usuario_atual
    usuario = None
    usuario_id = session.get("usuario_id")
    if usuario_id:
        try:
            usuario = obter_conexao().execute(
                """
                SELECT id, nome, usuario, perfil, ativo
                FROM usuarios
                WHERE id = ? AND ativo = 1
                """,
                (usuario_id,),
            ).fetchone()
        except sqlite3.Error:
            usuario = None
    g.usuario_atual = usuario
    return usuario


def _validar_novo_usuario(nome, usuario, senha, confirmacao):
    """Valida nome/usuário/senha. Retorna lista de erros em português."""
    erros = []
    if len(nome) < 2:
        erros.append("Informe o nome da pessoa.")
    if len(nome) > 100:
        erros.append("O nome deve ter no máximo 100 caracteres.")
    if not _PADRAO_USUARIO.match(usuario):
        erros.append(
            "O usuário deve ter de 3 a 30 caracteres, só com letras, "
            "números, ponto, hífen ou underline (ex.: maria.silva)."
        )
    if len(senha) < 4:
        erros.append("A senha deve ter pelo menos 4 caracteres.")
    if senha != confirmacao:
        erros.append("A confirmação da senha não confere.")
    return erros


def _criar_usuario(nome, usuario, senha, perfil):
    """Cria usuário com senha em hash. Retorna (id, erro)."""
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conexao = obter_conexao()
    try:
        cursor = conexao.execute(
            """
            INSERT INTO usuarios
                (nome, usuario, senha_hash, perfil, ativo, criado_em)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (nome, usuario, generate_password_hash(senha), perfil, agora),
        )
        conexao.commit()
        return cursor.lastrowid, None
    except sqlite3.IntegrityError:
        conexao.rollback()
        return None, "Já existe um usuário com esse login. Escolha outro."
    except sqlite3.Error:
        conexao.rollback()
        app.logger.exception("Erro ao criar usuário.")
        return None, "Não foi possível criar o usuário. Tente novamente."


def _entrar_na_sessao(usuario_id):
    """Abre a sessão do usuário, limpando carrinho da pessoa anterior."""
    session.clear()
    session["usuario_id"] = usuario_id
    session.permanent = True
    g.pop("usuario_atual", None)


def bloqueio_caixa_de_outra_pessoa(caixa_aberto):
    """
    Mensagem de bloqueio quando o caixa aberto é de outra pessoa.

    Admin pode mexer em emergência. Caixa antigo sem usuario_id
    (legado, de antes do login) não trava a loja.
    """
    usuario = usuario_atual()
    if caixa_aberto is None or usuario is None:
        return None
    if usuario["perfil"] == PERFIL_ADMIN:
        return None
    dono_id = caixa_aberto["usuario_id"]
    if dono_id is None or dono_id == usuario["id"]:
        return None
    dono = caixa_aberto["operador"] or "outra pessoa"
    return (
        f"O caixa aberto é de {dono}. Essa pessoa precisa fechar o "
        "caixa dela primeiro, para depois você abrir o seu."
    )


@app.before_request
def exigir_login_e_permissao():
    """Login obrigatório e permissão por perfil em todas as telas."""
    if request.endpoint in ENDPOINTS_PUBLICOS:
        return None

    # Primeiro acesso: ainda não existe nenhum usuário, então a dona
    # cria a conta dela. Não existe senha padrão.
    if not existe_algum_usuario():
        return redirect(url_for("primeiro_acesso"))

    usuario = usuario_atual()
    if usuario is None:
        session.pop("usuario_id", None)
        destino = request.full_path if request.method == "GET" else None
        if destino and destino.startswith("/") and not destino.startswith("//"):
            return redirect(url_for("login", proximo=destino))
        return redirect(url_for("login"))

    if (
        request.endpoint in ENDPOINTS_ADMIN
        and usuario["perfil"] != PERFIL_ADMIN
    ):
        flash(
            "Essa parte do sistema é só da administradora. "
            "Você pode vender no Atendimento e cuidar do seu caixa.",
            "aviso",
        )
        return redirect(url_for("atendimento"))

    return None


@app.route("/primeiro-acesso", methods=["GET", "POST"])
def primeiro_acesso():
    """Primeiro acesso: cria a conta da administradora (dona)."""
    if existe_algum_usuario():
        return redirect(url_for("login"))

    form = {"nome": "", "usuario": ""}
    if request.method == "POST":
        nome = request.form.get("nome", "").strip()
        usuario = request.form.get("usuario", "").strip()
        senha = request.form.get("senha", "")
        confirmacao = request.form.get("confirmacao", "")
        form = {"nome": nome, "usuario": usuario}

        erros = _validar_novo_usuario(nome, usuario, senha, confirmacao)
        if erros:
            for erro in erros:
                flash(erro, "erro")
            return render_template("primeiro_acesso.html", form=form), 400

        usuario_id, erro = _criar_usuario(
            nome, usuario, senha, PERFIL_ADMIN
        )
        if erro:
            flash(erro, "erro")
            return render_template("primeiro_acesso.html", form=form), 400

        _entrar_na_sessao(usuario_id)
        flash(
            f"Bem-vinda, {nome}! Sua conta de administradora foi criada. "
            "Guarde bem sua senha.",
            "sucesso",
        )
        return redirect(url_for("atendimento"))

    return render_template("primeiro_acesso.html", form=form)


@app.route("/login", methods=["GET", "POST"])
def login():
    """Tela de login de cada pessoa da loja."""
    if not existe_algum_usuario():
        return redirect(url_for("primeiro_acesso"))
    if usuario_atual() is not None:
        return redirect(url_for("atendimento"))

    form = {"usuario": ""}
    if request.method == "POST":
        usuario = request.form.get("usuario", "").strip()
        senha = request.form.get("senha", "")
        form = {"usuario": usuario}

        registro = obter_conexao().execute(
            """
            SELECT id, nome, usuario, senha_hash, perfil, ativo
            FROM usuarios
            WHERE usuario = ? COLLATE NOCASE
            """,
            (usuario,),
        ).fetchone()

        if (
            registro is None
            or not registro["ativo"]
            or not check_password_hash(registro["senha_hash"], senha)
        ):
            flash(
                "Usuário ou senha não conferem. Confira e tente de novo.",
                "erro",
            )
            return render_template("login.html", form=form), 401

        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conexao = obter_conexao()
        conexao.execute(
            "UPDATE usuarios SET ultimo_login_em = ? WHERE id = ?",
            (agora, registro["id"]),
        )
        conexao.commit()

        _entrar_na_sessao(registro["id"])
        flash(f"Olá, {registro['nome']}! Bom trabalho.", "sucesso")

        proximo = request.args.get("proximo", "")
        if (
            proximo.startswith("/")
            and not proximo.startswith("//")
            and not proximo.startswith("/login")
        ):
            return redirect(proximo)
        return redirect(url_for("atendimento"))

    return render_template("login.html", form=form)


@app.route("/sair", methods=["POST"])
def sair():
    """
    Sai do sistema. Na troca de turno, o funcionário fecha o caixa
    dele antes de sair; o próximo entra e abre um caixa novo.
    """
    usuario = usuario_atual()
    if usuario is not None and usuario["perfil"] != PERFIL_ADMIN:
        caixa_aberto = obter_caixa_aberto()
        if (
            caixa_aberto is not None
            and caixa_aberto["usuario_id"] == usuario["id"]
        ):
            flash(
                "Feche o seu caixa antes de sair. Assim o dinheiro do "
                "seu turno fica separado e a próxima pessoa abre um "
                "caixa novo no nome dela.",
                "aviso",
            )
            return redirect(url_for("fechar_caixa"))

    session.clear()
    g.pop("usuario_atual", None)
    flash("Você saiu do sistema. Até logo!", "sucesso")
    return redirect(url_for("login"))


@app.route("/usuarios", methods=["GET", "POST"])
def usuarios():
    """Gerenciamento de usuários (só administradora)."""
    conexao = obter_conexao()
    form = {"nome": "", "usuario": "", "perfil": PERFIL_FUNCIONARIO}

    if request.method == "POST":
        nome = request.form.get("nome", "").strip()
        usuario = request.form.get("usuario", "").strip()
        senha = request.form.get("senha", "")
        confirmacao = request.form.get("confirmacao", "")
        perfil = request.form.get("perfil", PERFIL_FUNCIONARIO).strip()
        form = {"nome": nome, "usuario": usuario, "perfil": perfil}

        erros = _validar_novo_usuario(nome, usuario, senha, confirmacao)
        if perfil not in PERFIS:
            erros.append("Escolha um perfil válido.")
        if erros:
            for erro in erros:
                flash(erro, "erro")
        else:
            _, erro = _criar_usuario(nome, usuario, senha, perfil)
            if erro:
                flash(erro, "erro")
            else:
                flash(
                    f"Usuário {usuario} criado para {nome} "
                    f"({ROTULOS_PERFIL[perfil]}).",
                    "sucesso",
                )
                return redirect(url_for("usuarios"))

    lista = conexao.execute(
        """
        SELECT id, nome, usuario, perfil, ativo, criado_em,
               ultimo_login_em
        FROM usuarios
        ORDER BY perfil = 'admin' DESC, nome COLLATE NOCASE
        """
    ).fetchall()
    return render_template("usuarios.html", usuarios=lista, form=form)


@app.route("/usuarios/<int:usuario_id>/senha", methods=["POST"])
def usuario_redefinir_senha(usuario_id):
    """Administradora redefine a senha de um usuário."""
    senha = request.form.get("senha", "")
    confirmacao = request.form.get("confirmacao", "")
    if len(senha) < 4:
        flash("A nova senha deve ter pelo menos 4 caracteres.", "erro")
        return redirect(url_for("usuarios"))
    if senha != confirmacao:
        flash("A confirmação da nova senha não confere.", "erro")
        return redirect(url_for("usuarios"))

    conexao = obter_conexao()
    registro = conexao.execute(
        "SELECT nome FROM usuarios WHERE id = ?", (usuario_id,)
    ).fetchone()
    if registro is None:
        flash("Usuário não encontrado.", "erro")
        return redirect(url_for("usuarios"))

    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conexao.execute(
        """
        UPDATE usuarios
        SET senha_hash = ?, atualizado_em = ?
        WHERE id = ?
        """,
        (generate_password_hash(senha), agora, usuario_id),
    )
    conexao.commit()
    flash(f"Senha de {registro['nome']} alterada.", "sucesso")
    return redirect(url_for("usuarios"))


@app.route("/usuarios/<int:usuario_id>/alternar-ativo", methods=["POST"])
def usuario_alternar_ativo(usuario_id):
    """Ativa/desativa um usuário, sem deixar a loja sem administradora."""
    atual = usuario_atual()
    conexao = obter_conexao()
    registro = conexao.execute(
        "SELECT id, nome, perfil, ativo FROM usuarios WHERE id = ?",
        (usuario_id,),
    ).fetchone()
    if registro is None:
        flash("Usuário não encontrado.", "erro")
        return redirect(url_for("usuarios"))

    if registro["ativo"]:
        if atual is not None and registro["id"] == atual["id"]:
            flash("Você não pode desativar a sua própria conta.", "erro")
            return redirect(url_for("usuarios"))
        if registro["perfil"] == PERFIL_ADMIN:
            admins_ativos = conexao.execute(
                """
                SELECT COUNT(*) AS total FROM usuarios
                WHERE perfil = 'admin' AND ativo = 1
                """
            ).fetchone()["total"]
            if admins_ativos <= 1:
                flash(
                    "Não dá para desativar a única administradora ativa.",
                    "erro",
                )
                return redirect(url_for("usuarios"))

    novo_ativo = 0 if registro["ativo"] else 1
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conexao.execute(
        "UPDATE usuarios SET ativo = ?, atualizado_em = ? WHERE id = ?",
        (novo_ativo, agora, usuario_id),
    )
    conexao.commit()
    flash(
        f"{registro['nome']} foi "
        + ("ativado e já pode entrar." if novo_ativo else "desativado e não entra mais."),
        "sucesso",
    )
    return redirect(url_for("usuarios"))


# ============================================================
# 5. PÁGINA INICIAL E PRODUTOS
# ============================================================

# NOVO: conta os produtos que vencem entre hoje e os próximos 15 dias.
# Usado pelo aviso global do cabeçalho e pelo contador do menu.
def contar_produtos_vencendo(dias=15):
    hoje = date.today()
    limite = hoje + timedelta(days=dias)

    try:
        conexao = obter_conexao()
        linha = conexao.execute(
            """
            SELECT COUNT(*) AS total
            FROM produtos
            WHERE data_validade IS NOT NULL
              AND data_validade <> ''
              AND date(data_validade) BETWEEN date(?) AND date(?)
            """,
            (hoje.isoformat(), limite.isoformat()),
        ).fetchone()
        return linha["total"] if linha else 0
    except sqlite3.Error:
        app.logger.exception("Erro ao contar produtos próximos do vencimento.")
        return 0


def carregar_dados_estoque():
    """Carrega produtos, resumo de vendas e produtos com estoque baixo."""
    conexao = obter_conexao()

    try:
        produtos = conexao.execute(
            """
            SELECT id, nome, codigo_barras, preco_custo, preco_venda, quantidade,
                   data_validade, numero_nota
            FROM produtos
            ORDER BY nome COLLATE NOCASE
            """
        ).fetchall()

        resumo = conexao.execute(
            """
            SELECT COUNT(DISTINCT COALESCE(grupo_id, 'antiga-' || id))
                       AS quantidade_vendas,
                   COALESCE(SUM(valor_total), 0) AS total_vendas
            FROM vendas
            """
        ).fetchone()

        total_vendas = resumo["total_vendas"]
        quantidade_vendas = resumo["quantidade_vendas"]

    except sqlite3.Error:
        app.logger.exception("Erro ao carregar os dados do mercadinho.")
        flash("Não foi possível carregar os dados do mercadinho.", "erro")
        produtos = []
        total_vendas = 0
        quantidade_vendas = 0

    baixo_estoque = [
        produto for produto in produtos if produto["quantidade"] <= ESTOQUE_BAIXO
    ]

    return produtos, baixo_estoque, total_vendas, quantidade_vendas


@app.route("/")
def index():
    """Redireciona para a tela de atendimento (tela inicial removida)."""
    return redirect(url_for("atendimento"))


@app.route("/estoque")
def estoque():
    """Lista os produtos em estoque com busca e ações."""
    produtos, baixo_estoque, total_vendas, quantidade_vendas = (
        carregar_dados_estoque()
    )

    # Paginação da listagem de produtos em estoque.
    por_pagina = 15
    total_produtos = len(produtos)
    total_paginas = max(1, (total_produtos + por_pagina - 1) // por_pagina)

    pagina = request.args.get("pagina", 1, type=int)
    if not pagina or pagina < 1:
        pagina = 1
    if pagina > total_paginas:
        pagina = total_paginas

    produtos_pagina = produtos[
        (pagina - 1) * por_pagina : pagina * por_pagina
    ]

    return render_template(
        "estoque.html",
        produtos=produtos_pagina,
        baixo_estoque=baixo_estoque,
        total_vendas=total_vendas,
        quantidade_vendas=quantidade_vendas,
        limite_estoque=ESTOQUE_BAIXO,
        pagina=pagina,
        total_paginas=total_paginas,
        total_produtos=total_produtos,
        por_pagina=por_pagina,
    )


# NOVO: aviso de produtos que vencem nos próximos 15 dias.
@app.route("/avisos-validade")
def avisos_validade():
    """Lista os produtos com validade entre hoje e os próximos 15 dias."""
    conexao = obter_conexao()
    hoje = date.today()
    limite = hoje + timedelta(days=15)

    produtos = conexao.execute(
        """
        SELECT id, nome, codigo_barras, quantidade, data_validade
        FROM produtos
        WHERE data_validade IS NOT NULL
          AND data_validade <> ''
          AND date(data_validade) BETWEEN date(?) AND date(?)
        ORDER BY date(data_validade), nome COLLATE NOCASE
        """,
        (hoje.isoformat(), limite.isoformat()),
    ).fetchall()

    # Calcula os dias restantes e a cor do alerta de cada produto.
    avisos = []
    for produto in produtos:
        try:
            validade = datetime.strptime(produto["data_validade"], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            continue

        dias_restantes = (validade - hoje).days
        avisos.append(
            {
                "id": produto["id"],
                "nome": produto["nome"],
                "codigo_barras": produto["codigo_barras"],
                "quantidade": produto["quantidade"],
                "data_validade": validade,
                "dias_restantes": dias_restantes,
                # 🔴 7 dias ou menos | 🟡 8 a 15 dias
                "alerta": "perigo" if dias_restantes <= 7 else "atencao",
            }
        )

    return render_template(
        "avisos_validade.html",
        avisos=avisos,
        hoje=hoje,
        limite=limite,
    )


@app.route("/cadastrar", methods=["GET", "POST"])
def cadastrar():
    """Exibe o formulário e cadastra um novo produto."""
    form = {}

    if request.method == "POST":
        form = {
            "nome": request.form.get("nome", "").strip(),
            "codigo_barras": request.form.get("codigo_barras", "").strip(),
            "preco_custo": request.form.get("preco_custo", "").strip(),
            "preco_venda": request.form.get("preco_venda", "").strip(),
            "quantidade": request.form.get("quantidade", "").strip(),
            # NOVO: campos opcionais de validade e nota fiscal.
            "data_validade": request.form.get("data_validade", "").strip(),
            "numero_nota": request.form.get("numero_nota", "").strip(),
        }
        valores, erros = validar_formulario_produto(form)

        if erros:
            for erro in erros:
                flash(erro, "erro")
            return render_template("cadastrar.html", form=form), 400

        try:
            with obter_conexao() as conexao:
                conexao.execute(
                    """
                    INSERT INTO produtos
                        (nome, codigo_barras, preco_custo, preco_venda, quantidade,
                         data_validade, numero_nota)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        valores["nome"],
                        valores["codigo_barras"],
                        valores["preco_custo"],
                        valores["preco_venda"],
                        valores["quantidade"],
                        valores["data_validade"],
                        valores["numero_nota"],
                    ),
                )

            flash(f"Produto “{valores['nome']}” cadastrado com sucesso!", "sucesso")

            if valores["preco_venda"] < valores["preco_custo"]:
                flash(
                    "Atenção: o preço de venda está abaixo do preço de custo.",
                    "aviso",
                )

            return redirect(url_for("index"))

        except sqlite3.Error:
            app.logger.exception("Erro ao cadastrar produto.")
            flash("Não foi possível salvar o produto. Tente novamente.", "erro")
            return render_template("cadastrar.html", form=form), 500

    return render_template("cadastrar.html", form=form)


@app.route("/produtos/<int:produto_id>/editar", methods=["GET", "POST"])
def editar_produto(produto_id):
    """Mostra o formulário preenchido e salva as alterações do produto."""
    conexao = obter_conexao()
    produto = conexao.execute(
        "SELECT * FROM produtos WHERE id = ?", (produto_id,)
    ).fetchone()

    if produto is None:
        flash("Produto não encontrado.", "erro")
        return redirect(url_for("index"))

    if request.method == "POST":
        form = {
            "nome": request.form.get("nome", "").strip(),
            "codigo_barras": request.form.get("codigo_barras", "").strip(),
            "preco_custo": request.form.get("preco_custo", "").strip(),
            "preco_venda": request.form.get("preco_venda", "").strip(),
            "quantidade": request.form.get("quantidade", "").strip(),
            # NOVO: campos opcionais de validade e nota fiscal.
            "data_validade": request.form.get("data_validade", "").strip(),
            "numero_nota": request.form.get("numero_nota", "").strip(),
        }

        valores, erros = validar_formulario_produto(form)

        if erros:
            for erro in erros:
                flash(erro, "erro")
            return render_template(
                "editar.html", produto=produto, form=form
            ), 400

        try:
            with conexao:
                conexao.execute(
                    """
                    UPDATE produtos
                    SET nome = ?,
                        codigo_barras = ?,
                        preco_custo = ?,
                        preco_venda = ?,
                        quantidade = ?,
                        data_validade = ?,
                        numero_nota = ?
                    WHERE id = ?
                    """,
                    (
                        valores["nome"],
                        valores["codigo_barras"],
                        valores["preco_custo"],
                        valores["preco_venda"],
                        valores["quantidade"],
                        valores["data_validade"],
                        valores["numero_nota"],
                        produto_id,
                    ),
                )

            flash(f"Produto “{valores['nome']}” atualizado com sucesso!", "sucesso")

            if valores["preco_venda"] < valores["preco_custo"]:
                flash(
                    "Atenção: o preço de venda está abaixo do preço de custo.",
                    "aviso",
                )

            return redirect(url_for("index"))

        except sqlite3.Error:
            app.logger.exception("Erro ao editar produto.")
            flash("Não foi possível atualizar o produto. Tente novamente.", "erro")
            return render_template("editar.html", produto=produto, form=form), 500

    # GET: preenche o formulário com os dados atuais.
    form = {
        "nome": produto["nome"],
        "codigo_barras": produto["codigo_barras"] or "",
        "preco_custo": f"{produto['preco_custo']:.2f}",
        "preco_venda": f"{produto['preco_venda']:.2f}",
        "quantidade": produto["quantidade"],
        # NOVO: campos opcionais de validade e nota fiscal.
        "data_validade": produto["data_validade"] or "",
        "numero_nota": produto["numero_nota"] or "",
    }
    return render_template("editar.html", produto=produto, form=form)


@app.route("/produtos/<int:produto_id>/excluir", methods=["POST"])
def excluir_produto(produto_id):
    """
    Exclui um produto. A confirmação é feita na interface.

    Se o produto já tiver vendas, a chave estrangeira impede a exclusão
    para preservar o histórico dos relatórios e gráficos.
    """
    conexao = obter_conexao()
    produto = conexao.execute(
        "SELECT id, nome FROM produtos WHERE id = ?", (produto_id,)
    ).fetchone()

    if produto is None:
        flash("Produto não encontrado.", "erro")
        return redirect(url_for("index"))

    try:
        with conexao:
            conexao.execute("DELETE FROM produtos WHERE id = ?", (produto_id,))

        flash(f"Produto “{produto['nome']}” excluído com sucesso!", "sucesso")

    except sqlite3.IntegrityError:
        flash(
            "Não é possível excluir este produto porque existem vendas "
            "registradas para ele. O histórico precisa ser preservado.",
            "erro",
        )

    except sqlite3.Error:
        app.logger.exception("Erro ao excluir produto.")
        flash("Não foi possível excluir o produto. Tente novamente.", "erro")

    return redirect(url_for("index"))


# ============================================================
# 6. VENDAS
# ============================================================

@app.route("/vender/<int:produto_id>", methods=["GET", "POST"])
def vender(produto_id):
    """
    GET: abre a página para escolher quantidade e forma de pagamento.
    POST: registra a venda e dá baixa no estoque.
    """
    conexao = obter_conexao()

    caixa_aberto = obter_caixa_aberto()
    if caixa_aberto is None:
        flash(
            "O caixa está fechado. Abra o caixa antes de registrar vendas.",
            "aviso",
        )
        return redirect(url_for("fechar_caixa"))
    bloqueio = bloqueio_caixa_de_outra_pessoa(caixa_aberto)
    if bloqueio:
        flash(bloqueio, "aviso")
        return redirect(url_for("fechar_caixa"))

    if request.method == "GET":
        produto = conexao.execute(
            """
            SELECT id, nome, preco_venda, quantidade
            FROM produtos
            WHERE id = ?
            """,
            (produto_id,),
        ).fetchone()

        if produto is None:
            flash("Produto não encontrado.", "erro")
            return redirect(url_for("index"))

        if produto["quantidade"] <= 0:
            flash(f"“{produto['nome']}” está sem estoque.", "aviso")
            return redirect(url_for("index"))

        return render_template("nova_venda.html", produto=produto)

    # -------------------- POST: registrar venda --------------------
    forma_pagamento = request.form.get("forma_pagamento", "").strip()

    if forma_pagamento not in FORMAS_PAGAMENTO:
        flash("Escolha uma forma de pagamento válida.", "erro")
        return redirect(url_for("vender", produto_id=produto_id))

    texto_quantidade = request.form.get("quantidade", "").strip()

    try:
        quantidade = int(texto_quantidade)
        if quantidade <= 0:
            raise ValueError
    except ValueError:
        flash("Quantidade inválida. Digite um número inteiro maior que zero.", "erro")
        return redirect(url_for("vender", produto_id=produto_id))

    try:
        # A transação garante que a conferência e a baixa do estoque
        # aconteçam juntas, evitando vender mais do que existe.
        conexao.execute("BEGIN IMMEDIATE")

        produto = conexao.execute(
            """
            SELECT id, nome, preco_venda, quantidade
            FROM produtos
            WHERE id = ?
            """,
            (produto_id,),
        ).fetchone()

        if produto is None:
            conexao.rollback()
            flash("Produto não encontrado.", "erro")
            return redirect(url_for("index"))

        if quantidade > produto["quantidade"]:
            conexao.rollback()
            flash(
                f"Estoque insuficiente! “{produto['nome']}” possui apenas "
                f"{produto['quantidade']} unidade(s).",
                "erro",
            )
            return redirect(url_for("vender", produto_id=produto_id))

        valor_total = round(produto["preco_venda"] * quantidade, 2)
        data_venda = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        conexao.execute(
            """
            UPDATE produtos
            SET quantidade = quantidade - ?
            WHERE id = ?
            """,
            (quantidade, produto_id),
        )

        conexao.execute(
            """
            INSERT INTO vendas
                (data, produto_id, quantidade, valor_total, forma_pagamento,
                 operador)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                data_venda,
                produto_id,
                quantidade,
                valor_total,
                forma_pagamento,
                usuario_atual()["nome"] if usuario_atual() else None,
            ),
        )

        conexao.commit()

    except sqlite3.Error:
        conexao.rollback()
        app.logger.exception("Erro ao registrar venda.")
        flash("Não foi possível registrar a venda. Tente novamente.", "erro")
        return redirect(url_for("vender", produto_id=produto_id))

    restante = produto["quantidade"] - quantidade

    flash(
        f"Venda registrada com sucesso! {quantidade}x “{produto['nome']}” — "
        f"{filtro_moeda(valor_total)} via {forma_pagamento}.",
        "sucesso",
    )

    if restante == 0:
        flash(f"⚠️ “{produto['nome']}” esgotou no estoque.", "aviso")
    elif restante <= ESTOQUE_BAIXO:
        flash(
            f"⚠️ Estoque baixo: restam {restante} unidade(s) de "
            f"“{produto['nome']}”.",
            "aviso",
        )

    return redirect(url_for("index"))


# ============================================================
# 6.1 ATENDIMENTO COM CARRINHO (UM CLIENTE POR VEZ)
# ============================================================

@app.route("/atendimento")
def atendimento():
    """
    Abre a tela de atendimento.

    O carrinho fica guardado na sessão, então ele continua na tela mesmo
    que a página seja recarregada. Um cliente é atendido por vez.
    """
    itens, total, quantidade_total = montar_carrinho()

    return render_template(
        "atendimento.html",
        itens=itens,
        total=total,
        quantidade_total=quantidade_total,
        caixa_aberto=obter_caixa_aberto(),
    )


@app.route("/atendimento/sugestoes")
def atendimento_sugestoes():
    """
    Sugestões de produtos para a busca automática da tela de atendimento.

    Enquanto o atendente digita letras (nome) ou números (código), a tela
    pede estas sugestões e mostra a lista num painel abaixo do campo.
    """
    termo = (request.args.get("q") or "").strip()

    if not termo:
        return jsonify([])

    conexao = obter_conexao()
    resultados = conexao.execute(
        """
            SELECT id, nome, codigo_barras, preco_venda, quantidade
            FROM produtos
            WHERE UPPER(nome) LIKE UPPER(?)
               OR UPPER(codigo_barras) LIKE UPPER(?)
            ORDER BY
                CASE
                    WHEN UPPER(nome) LIKE UPPER(?) THEN 0
                    WHEN UPPER(codigo_barras) LIKE UPPER(?) THEN 1
                    ELSE 2
                END,
                nome COLLATE NOCASE
            LIMIT 20
        """,
        (f"%{termo}%", f"%{termo}%", f"{termo}%", f"{termo}%"),
    ).fetchall()

    return jsonify([dict(linha) for linha in resultados])


@app.route("/atendimento/adicionar", methods=["POST"])
def atendimento_adicionar():
    """
    Recebe o código/nome do produto e adiciona 1 unidade ao carrinho.

    O formulário é enviado pelo leitor de código de barras (que digita o
    código e aperta Enter). Depois a página é recarregada com a caixa
    vazia e já focada, pronta para o próximo produto.

    Também aceita 'produto_id', que é como a busca automática envia o
    produto escolhido na lista de sugestões.
    """
    codigo = request.form.get("codigo", "").strip()
    produto_id = (request.form.get("produto_id") or "").strip()
    acao = (request.form.get("acao") or "adicionar").strip().lower()

    if not codigo and not produto_id:
        flash("Passe o código ou digite o nome de um produto.", "aviso")
        return redirect(url_for("atendimento"))

    conexao = obter_conexao()

    if acao == "buscar":
        # Busca manual: código parcial ou nome — sempre lista os resultados.
        resultados = obter_resultados_busca(conexao, codigo)

        if not resultados:
            flash(f"Nenhum produto encontrado com os termos “{codigo}”.", "erro")
            return redirect(url_for("atendimento"))

        itens, total, quantidade_total = montar_carrinho()

        return render_template(
            "atendimento.html",
            itens=itens,
            total=total,
            quantidade_total=quantidade_total,
            resultados=resultados,
        )

    # Produto escolhido na lista de sugestões: busca direta pelo ID.
    if produto_id:
        codigo = produto_id

        produto = None
        if produto_id.isdigit():
            produto = conexao.execute(
                """
                    SELECT id, nome, codigo_barras, preco_venda, quantidade
                    FROM produtos
                    WHERE id = ?
                """,
                (int(produto_id),),
            ).fetchone()

        produtos = [produto] if produto is not None else []
    else:
        # Fluxo do leitor: código completo e exato.
        produtos = obter_produtos_por_codigo_exata(codigo)

    if len(produtos) > 1:
        itens, total, quantidade_total = montar_carrinho()

        return render_template(
            "atendimento.html",
            itens=itens,
            total=total,
            quantidade_total=quantidade_total,
            resultados=produtos,
        )

    if len(produtos) == 0:
        flash(f"Produto {codigo} não encontrado — verifique o código.", "erro")
        return redirect(url_for("atendimento"))

    produto = produtos[0]

    carrinho = ler_carrinho()
    quantidade_atual = next(
        (
            item["quantidade"]
            for item in carrinho
            if item["produto_id"] == produto["id"]
        ),
        0,
    )

    if produto["quantidade"] <= 0:
        flash(f"“{produto['nome']}” está sem estoque.", "aviso")
        return redirect(url_for("atendimento"))

    if quantidade_atual >= produto["quantidade"]:
        flash(
            f"Estoque insuficiente: “{produto['nome']}” possui apenas "
            f"{produto['quantidade']} unidade(s).",
            "aviso",
        )
        return redirect(url_for("atendimento"))

    if quantidade_atual == 0:
        carrinho.append({"produto_id": produto["id"], "quantidade": 1})
    else:
        for item in carrinho:
            if item["produto_id"] == produto["id"]:
                item["quantidade"] += 1
                break

    gravar_carrinho(carrinho)

    flash(f"“{produto['nome']}” adicionado ao carrinho.", "sucesso")
    return redirect(url_for("atendimento"))


@app.route("/atendimento/alterar", methods=["POST"])
def atendimento_alterar():
    """Altera manualmente a quantidade de um item (0 remove o item)."""
    try:
        produto_id = int(request.form.get("produto_id", ""))
        quantidade = int(request.form.get("quantidade", ""))
    except (TypeError, ValueError):
        flash("Quantidade inválida.", "erro")
        return redirect(url_for("atendimento"))

    if quantidade < 0:
        flash("A quantidade não pode ser negativa.", "erro")
        return redirect(url_for("atendimento"))

    conexao = obter_conexao()
    produto = conexao.execute(
        "SELECT id, nome, quantidade FROM produtos WHERE id = ?",
        (produto_id,),
    ).fetchone()

    if produto is None:
        flash("Produto não encontrado.", "erro")
        return redirect(url_for("atendimento"))

    quantidade = min(quantidade, produto["quantidade"])

    if quantidade == 0:
        carrinho = [
            item
            for item in ler_carrinho()
            if item["produto_id"] != produto_id
        ]
    else:
        carrinho = ler_carrinho()
        encontrado = False
        for item in carrinho:
            if item["produto_id"] == produto_id:
                item["quantidade"] = quantidade
                encontrado = True
                break
        if not encontrado:
            carrinho.append(
                {"produto_id": produto_id, "quantidade": quantidade}
            )

    gravar_carrinho(carrinho)

    if quantidade > 0 and quantidade == produto["quantidade"]:
        flash(
            f"Quantidade limitada ao estoque disponível de "
            f"“{produto['nome']}” ({produto['quantidade']} un.).",
            "aviso",
        )

    return redirect(url_for("atendimento"))


@app.route("/atendimento/remover", methods=["POST"])
def atendimento_remover():
    """Remove um item do carrinho."""
    try:
        produto_id = int(request.form.get("produto_id", ""))
    except (TypeError, ValueError):
        flash("Produto inválido.", "erro")
        return redirect(url_for("atendimento"))

    carrinho = [
        item for item in ler_carrinho() if item["produto_id"] != produto_id
    ]
    gravar_carrinho(carrinho)

    flash("Item removido do carrinho.", "info")
    return redirect(url_for("atendimento"))


@app.route("/atendimento/cancelar", methods=["POST"])
def atendimento_cancelar():
    """Esvazia o carrinho e começa um novo atendimento do zero."""
    gravar_carrinho([])
    flash("Atendimento cancelado. O carrinho está vazio.", "info")
    return redirect(url_for("atendimento"))


@app.route("/atendimento/finalizar", methods=["POST"])
def atendimento_finalizar():
    """
    Fecha o atendimento: baixa o estoque e grava a venda completa.

    Todos os itens do carrinho recebem o mesmo grupo_id e a mesma data,
    então no histórico eles aparecem como UMA única venda do cliente.
    """
    forma_pagamento = request.form.get("forma_pagamento", "").strip()
    fiado_nome = request.form.get("fiado_nome", "").strip()

    caixa_aberto = obter_caixa_aberto()
    if caixa_aberto is None:
        flash(
            "O caixa está fechado. Abra o caixa antes de registrar vendas.",
            "aviso",
        )
        return redirect(url_for("fechar_caixa"))
    bloqueio = bloqueio_caixa_de_outra_pessoa(caixa_aberto)
    if bloqueio:
        flash(bloqueio, "aviso")
        return redirect(url_for("fechar_caixa"))

    if forma_pagamento not in FORMAS_PAGAMENTO_ATENDIMENTO:
        flash("Escolha uma forma de pagamento válida.", "erro")
        return redirect(url_for("atendimento"))

    eh_fiado = forma_pagamento == FORMA_FIADO
    if eh_fiado and not fiado_nome:
        flash(
            "Informe o nome de quem está comprando fiado.",
            "erro",
        )
        return redirect(url_for("atendimento"))
    if len(fiado_nome) > 100:
        flash("O nome do fiado deve ter no máximo 100 caracteres.", "erro")
        return redirect(url_for("atendimento"))

    # Relê o carrinho do banco para conferir preços e estoque atuais.
    itens, total, quantidade_total = montar_carrinho()

    if not itens:
        flash(
            "O carrinho está vazio. Adicione pelo menos um produto.",
            "aviso",
        )
        return redirect(url_for("atendimento"))

    conexao = obter_conexao()
    grupo_id = uuid.uuid4().hex
    data_venda = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        # Uma única transação para todos os itens: ou a venda inteira é
        # registrada, ou nada é alterado.
        conexao.execute("BEGIN IMMEDIATE")

        # Confere o estoque de todos os itens antes de dar baixa.
        for item in itens:
            produto = conexao.execute(
                "SELECT nome, quantidade FROM produtos WHERE id = ?",
                (item["produto_id"],),
            ).fetchone()

            if produto is None:
                conexao.rollback()
                flash(
                    f"O produto “{item['nome']}” não existe mais. "
                    "Remova-o do carrinho.",
                    "erro",
                )
                return redirect(url_for("atendimento"))

            if item["quantidade"] > produto["quantidade"]:
                conexao.rollback()
                flash(
                    f"Estoque insuficiente para “{item['nome']}”: restam "
                    f"{produto['quantidade']} unidade(s).",
                    "erro",
                )
                return redirect(url_for("atendimento"))

        # No fiado, cada item sobe 30%. O ajuste de centavos no último
        # item faz a soma bater com o total exibido (total x 1,30).
        if eh_fiado:
            total_final = round(total * ACRESCIMO_FIADO, 2)
            valores_itens = [
                round(item["subtotal"] * ACRESCIMO_FIADO, 2)
                for item in itens
            ]
            valores_itens[-1] = round(
                valores_itens[-1]
                + (total_final - round(sum(valores_itens), 2)),
                2,
            )
        else:
            total_final = total
            valores_itens = [item["subtotal"] for item in itens]

        for item, valor_item in zip(itens, valores_itens):
            conexao.execute(
                """
                UPDATE produtos
                SET quantidade = quantidade - ?
                WHERE id = ?
                """,
                (item["quantidade"], item["produto_id"]),
            )

            conexao.execute(
                """
                INSERT INTO vendas
                    (data, produto_id, quantidade, valor_total,
                     forma_pagamento, grupo_id, fiado_nome, operador)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data_venda,
                    item["produto_id"],
                    item["quantidade"],
                    valor_item,
                    forma_pagamento,
                    grupo_id,
                    fiado_nome if eh_fiado else None,
                    usuario_atual()["nome"] if usuario_atual() else None,
                ),
            )

        conexao.commit()

    except sqlite3.Error:
        conexao.rollback()
        app.logger.exception("Erro ao finalizar o atendimento.")
        flash(
            "Não foi possível finalizar a venda. Tente novamente.",
            "erro",
        )
        return redirect(url_for("atendimento"))

    # Carrinho limpo: a tela fica pronta para o próximo cliente.
    gravar_carrinho([])

    plural_itens = "item" if quantidade_total == 1 else "itens"

    if eh_fiado:
        flash(
            "✅ Venda fiado registrada! Atendimento encerrado. "
            f"{fiado_nome} ficou devendo {filtro_moeda(total_final)} "
            f"({quantidade_total} {plural_itens}, já com os 30%). "
            "Esse valor fica a receber e não entrou no caixa de hoje.",
            "sucesso",
        )
    else:
        flash(
            "✅ Venda registrada! Atendimento encerrado. "
            f"Total {filtro_moeda(total_final)} "
            f"({quantidade_total} {plural_itens}) "
            f"via {forma_pagamento}.",
            "sucesso",
        )

    # Avisos de estoque baixo para os itens que acabaram de sair.
    for item in itens:
        restante = conexao.execute(
            "SELECT quantidade FROM produtos WHERE id = ?",
            (item["produto_id"],),
        ).fetchone()["quantidade"]

        if restante == 0:
            flash(f"⚠️ “{item['nome']}” esgotou no estoque.", "aviso")
        elif restante <= ESTOQUE_BAIXO:
            flash(
                f"⚠️ Estoque baixo: restam {restante} unidade(s) de "
                f"“{item['nome']}”.",
                "aviso",
            )

    return redirect(url_for("atendimento"))


# ============================================================
# 7. RELATÓRIO DE VENDAS
# ============================================================

@app.route("/vendas")
def vendas():
    """
    Mostra o histórico completo, com forma de pagamento e total geral.

    Aceita filtros de período via query string:
        ?periodo=hoje|3dias|7dias|mes|todos|personalizado
        ?de=AAAA-MM-DD  ?ate=AAAA-MM-DD
    """
    periodo_info = resolver_periodo(
        request.args.get("periodo"),
        request.args.get("de"),
        request.args.get("ate"),
    )

    conexao = obter_conexao()

    clausula, params = montar_filtro_sql(periodo_info)

    try:
        sql = """
            SELECT v.id,
                   v.data,
                   v.quantidade,
                   v.valor_total,
                   v.forma_pagamento,
                   v.fiado_nome,
                   v.fiado_pago_em,
                   v.fiado_forma_pagamento,
                   COALESCE(v.grupo_id, 'antiga-' || v.id) AS grupo,
                   COALESCE(p.nome, 'Produto removido') AS produto
            FROM vendas AS v
            LEFT JOIN produtos AS p ON p.id = v.produto_id
        """
        if clausula:
            sql += " WHERE " + clausula
        sql += " ORDER BY v.data DESC, v.id DESC"

        registros = conexao.execute(sql, params).fetchall()

        # Total do período filtrado.
        sql_total = "SELECT COALESCE(SUM(valor_total), 0) AS total FROM vendas"
        if clausula:
            sql_total += " WHERE " + clausula
        total_periodo = conexao.execute(sql_total, params).fetchone()["total"]

        # Total geral vendido (todo o histórico), para referência.
        # O fiado em aberto aparece separado como total a receber.
        total_geral = conexao.execute(
            "SELECT COALESCE(SUM(valor_total), 0) AS total FROM vendas"
        ).fetchone()["total"]

    except sqlite3.Error:
        app.logger.exception("Erro ao carregar o relatório de vendas.")
        flash("Não foi possível carregar o relatório de vendas.", "erro")
        registros = []
        total_periodo = 0
        total_geral = 0

    # Agrupa as linhas do banco por venda (cliente).
    vendas_agrupadas = {}

    for registro in registros:
        grupo = registro["grupo"]

        if grupo not in vendas_agrupadas:
            vendas_agrupadas[grupo] = {
                "grupo": grupo,
                "data": registro["data"],
                "forma_pagamento": registro["forma_pagamento"],
                "fiado_nome": registro["fiado_nome"],
                "fiado_pago_em": registro["fiado_pago_em"],
                "fiado_forma_pagamento": registro["fiado_forma_pagamento"],
                "quantidade": 0,
                "valor_total": 0.0,
                "itens": [],
            }

        venda = vendas_agrupadas[grupo]
        quantidade = registro["quantidade"]

        venda["quantidade"] += quantidade
        venda["valor_total"] = round(
            venda["valor_total"] + registro["valor_total"], 2
        )
        venda["itens"].append(
            {
                "produto": registro["produto"],
                "quantidade": quantidade,
                "preco_unitario": (
                    round(registro["valor_total"] / quantidade, 2)
                    if quantidade
                    else 0.0
                ),
                "subtotal": registro["valor_total"],
            }
        )

    lista_vendas = list(vendas_agrupadas.values())

    # Paginação da listagem (para não gerar uma lista gigante na tela).
    por_pagina = 10
    total_vendas = len(lista_vendas)
    total_paginas = max(1, (total_vendas + por_pagina - 1) // por_pagina)

    pagina = request.args.get("pagina", 1, type=int)
    if not pagina or pagina < 1:
        pagina = 1
    if pagina > total_paginas:
        pagina = total_paginas

    inicio = (pagina - 1) * por_pagina
    vendas_pagina = lista_vendas[inicio:inicio + por_pagina]

    return render_template(
        "vendas.html",
        vendas=vendas_pagina,
        total_fiado_receber=obter_total_fiado_receber(),
        total_periodo=total_periodo,
        total_geral=total_geral,
        periodo=periodo_info,
        pagina=pagina,
        total_paginas=total_paginas,
        total_vendas=total_vendas,
        por_pagina=por_pagina,
    )


@app.route("/vendas/<grupo>")
def venda_detalhe(grupo):
    """
    Mostra o detalhe de uma venda (um atendimento finalizado).

    O histórico agrupa os itens por atendimento (mesmo grupo_id), então a
    URL recebe o identificador do grupo da venda.
    """
    conexao = obter_conexao()

    sql = """
        SELECT v.id,
               v.data,
               v.quantidade,
               v.valor_total,
               v.forma_pagamento,
               v.fiado_nome,
               v.fiado_pago_em,
               v.fiado_forma_pagamento,
               COALESCE(v.grupo_id, 'antiga-' || v.id) AS grupo,
               COALESCE(p.nome, 'Produto removido') AS produto
        FROM vendas AS v
        LEFT JOIN produtos AS p ON p.id = v.produto_id
        WHERE COALESCE(v.grupo_id, 'antiga-' || v.id) = ?
        ORDER BY v.data DESC, v.id DESC
    """

    registros = conexao.execute(sql, (grupo,)).fetchall()

    if not registros:
        flash("Venda não encontrada.", "erro")
        return redirect(url_for("vendas"))

    venda = {
        "grupo": grupo,
        "data": registros[0]["data"],
        "forma_pagamento": registros[0]["forma_pagamento"],
        "fiado_nome": registros[0]["fiado_nome"],
        "fiado_pago_em": registros[0]["fiado_pago_em"],
        "fiado_forma_pagamento": registros[0]["fiado_forma_pagamento"],
        "quantidade": sum(r["quantidade"] for r in registros),
        "valor_total": round(sum(r["valor_total"] for r in registros), 2),
        "itens": [
            {
                "produto": r["produto"],
                "quantidade": r["quantidade"],
                "preco_unitario": (
                    round(r["valor_total"] / r["quantidade"], 2)
                    if r["quantidade"]
                    else 0.0
                ),
                "subtotal": r["valor_total"],
            }
            for r in registros
        ],
    }

    return render_template("vendas_detalhe.html", venda=venda)



# ============================================================
# 7.1 VENDAS FIADO (LISTA DE FIADOS)
# ============================================================

@app.route("/vendas-fiado")
def vendas_fiado():
    """Lista os fiados em aberto e pagos, com o total a receber."""
    conexao = obter_conexao()
    registros = conexao.execute(
        """
        SELECT v.id, v.data, v.quantidade, v.valor_total,
               v.fiado_nome, v.fiado_pago_em, v.fiado_forma_pagamento,
               COALESCE(v.grupo_id, 'antiga-' || v.id) AS grupo,
               COALESCE(p.nome, 'Produto removido') AS produto
        FROM vendas AS v
        LEFT JOIN produtos AS p ON p.id = v.produto_id
        WHERE v.forma_pagamento = 'Fiado'
        ORDER BY v.data DESC, v.id DESC
        """
    ).fetchall()

    fiados_agrupados = {}
    for registro in registros:
        grupo = registro["grupo"]
        if grupo not in fiados_agrupados:
            fiados_agrupados[grupo] = {
                "grupo": grupo,
                "data": registro["data"],
                "fiado_nome": registro["fiado_nome"] or "Sem nome",
                "fiado_pago_em": registro["fiado_pago_em"],
                "fiado_forma_pagamento": registro["fiado_forma_pagamento"],
                "pago": registro["fiado_pago_em"] is not None,
                "quantidade": 0,
                "valor_total": 0.0,
                "itens": [],
            }
        fiado = fiados_agrupados[grupo]
        fiado["quantidade"] += registro["quantidade"]
        fiado["valor_total"] = round(
            fiado["valor_total"] + registro["valor_total"], 2
        )
        fiado["itens"].append(
            {
                "produto": registro["produto"],
                "quantidade": registro["quantidade"],
                "subtotal": registro["valor_total"],
            }
        )

    lista_fiados = list(fiados_agrupados.values())
    # Abertos primeiro (são os que precisam de ação), depois os pagos.
    lista_fiados.sort(key=lambda f: (f["pago"],))
    total_receber = round(
        sum(f["valor_total"] for f in lista_fiados if not f["pago"]), 2
    )
    total_pago = round(
        sum(f["valor_total"] for f in lista_fiados if f["pago"]), 2
    )

    return render_template(
        "fiados.html",
        fiados=lista_fiados,
        total_receber=total_receber,
        total_pago=total_pago,
        caixa_aberto=obter_caixa_aberto(),
    )


@app.route("/vendas-fiado/<grupo>/pagar", methods=["POST"])
def vendas_fiado_pagar(grupo):
    """
    Marca um fiado como pago.

    Grava a data e a forma do pagamento; a partir daí o valor entra no
    caixa do dia do pagamento, na forma escolhida. Não cria venda nova
    nem mexe no estoque. Marcar de novo não conta duas vezes.
    """
    forma_pagamento = request.form.get("forma_pagamento", "").strip()

    if forma_pagamento not in FORMAS_PAGAMENTO:
        flash(
            "Escolha como a pessoa pagou: Dinheiro, Pix, "
            "Cartão Crédito ou Cartão Débito.",
            "erro",
        )
        return redirect(url_for("vendas_fiado"))

    caixa_aberto = obter_caixa_aberto()
    if caixa_aberto is None:
        flash(
            "O caixa está fechado. Abra o caixa antes de receber o "
            "pagamento do fiado, para o valor entrar no caixa certo.",
            "aviso",
        )
        return redirect(url_for("fechar_caixa"))
    bloqueio = bloqueio_caixa_de_outra_pessoa(caixa_aberto)
    if bloqueio:
        flash(bloqueio, "aviso")
        return redirect(url_for("fechar_caixa"))

    conexao = obter_conexao()
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        conexao.execute("BEGIN IMMEDIATE")
        cursor = conexao.execute(
            """
            UPDATE vendas
            SET fiado_pago_em = ?, fiado_forma_pagamento = ?,
                fiado_pago_por = ?
            WHERE COALESCE(grupo_id, 'antiga-' || id) = ?
              AND forma_pagamento = 'Fiado'
              AND fiado_pago_em IS NULL
            """,
            (
                agora,
                forma_pagamento,
                usuario_atual()["nome"] if usuario_atual() else None,
                grupo,
            ),
        )
        if cursor.rowcount == 0:
            conexao.rollback()
            flash(
                "Esse fiado não foi encontrado ou já estava pago. "
                "Nada foi contado de novo.",
                "aviso",
            )
            return redirect(url_for("vendas_fiado"))

        linha = conexao.execute(
            """
            SELECT fiado_nome, COALESCE(SUM(valor_total), 0) AS total
            FROM vendas
            WHERE COALESCE(grupo_id, 'antiga-' || id) = ?
              AND forma_pagamento = 'Fiado'
            """,
            (grupo,),
        ).fetchone()
        conexao.commit()
    except sqlite3.Error:
        conexao.rollback()
        app.logger.exception("Erro ao marcar fiado como pago.")
        flash("Não foi possível marcar como pago. Tente novamente.", "erro")
        return redirect(url_for("vendas_fiado"))

    flash(
        f"✅ Fiado de {linha['fiado_nome'] or 'cliente'} marcado como "
        f"pago: {filtro_moeda(linha['total'])} via {forma_pagamento}. "
        "O valor entrou no caixa de hoje.",
        "sucesso",
    )
    return redirect(url_for("vendas_fiado"))


# ============================================================
# 8. CAIXA (ABERTURA E FECHAMENTO)
# ============================================================

def _converter_valor_monetario(texto):
    """
    Converte um valor digitado pelo usuário em float.

    Aceita '50', '50,00', '50.00' e '1.234,56'. Retorna None quando o
    texto não representa um valor válido maior ou igual a zero.
    """
    texto = (texto or "").strip()
    if not texto:
        return None

    if "," in texto:
        # No padrão brasileiro, o ponto separa milhares e a vírgula decimais.
        texto = texto.replace(".", "").replace(",", ".")

    try:
        valor = float(texto)
    except ValueError:
        return None

    if valor < 0 or math.isnan(valor) or math.isinf(valor):
        return None

    return round(valor, 2)


@app.route("/abrir-caixa", methods=["GET", "POST"])
def abrir_caixa():
    """Abre um novo caixa informando o fundo de troco."""
    if request.method == "GET":
        return redirect(url_for("fechar_caixa"))

    if obter_caixa_aberto() is not None:
        flash(
            "Já existe um caixa aberto. Feche-o antes de abrir outro.",
            "aviso",
        )
        return redirect(url_for("fechar_caixa"))

    valor_inicial = _converter_valor_monetario(
        request.form.get("valor_inicial")
    )
    if valor_inicial is None:
        flash("Informe um valor inicial válido (ex.: 50,00).", "erro")
        return redirect(url_for("fechar_caixa"))

    # Operador é quem está logado; não depende de campo manual.
    usuario = usuario_atual()
    operador = usuario["nome"] if usuario else None

    conexao = obter_conexao()
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        conexao.execute(
            """
            INSERT INTO caixas
                (aberto_em, valor_inicial, operador, usuario_id, status)
            VALUES (?, ?, ?, ?, 'aberto')
            """,
            (
                agora,
                valor_inicial,
                operador,
                usuario["id"] if usuario else None,
            ),
        )
        conexao.commit()
    except sqlite3.Error:
        conexao.rollback()
        app.logger.exception("Erro ao abrir o caixa.")
        flash("Não foi possível abrir o caixa. Tente novamente.", "erro")
        return redirect(url_for("fechar_caixa"))

    flash(
        f"Caixa aberto com fundo de troco de {filtro_moeda(valor_inicial)}.",
        "sucesso",
    )
    return redirect(url_for("fechar_caixa"))


@app.route("/historico-caixa")
def historico_caixa():
    """Exibe apenas o histórico de fechamentos."""
    historico = []
    try:
        conexao = obter_conexao()
        historico = conexao.execute(
            """
            SELECT id, aberto_em, fechado_em, valor_inicial, valor_contado,
                   total_vendas, total_dinheiro, quantidade_vendas,
                   diferenca, observacao, operador, fechado_por
            FROM caixas
            WHERE status = 'fechado'
            ORDER BY fechado_em DESC, id DESC
            """
        ).fetchall()
    except sqlite3.Error:
        app.logger.exception("Erro ao carregar o histórico de caixas.")
        flash("Não foi possível carregar o histórico de caixas.", "erro")
        historico = []

    # Paginação do histórico de fechamentos.
    por_pagina = 15
    total_caias = len(historico)
    total_paginas = max(1, (total_caias + por_pagina - 1) // por_pagina)

    pagina = request.args.get("pagina", 1, type=int)
    if not pagina or pagina < 1:
        pagina = 1
    if pagina > total_paginas:
        pagina = total_paginas

    historico_pagina = historico[
        (pagina - 1) * por_pagina : pagina * por_pagina
    ]

    return render_template(
        "historico_caixa.html",
        historico=historico_pagina,
        pagina=pagina,
        total_paginas=total_paginas,
        total_caias=total_caias,
        por_pagina=por_pagina,
    )


@app.route("/fechar-caixa", methods=["GET", "POST"])
def fechar_caixa():
    """Mostra o caixa aberto, permite fechá-lo e exibe o histórico."""
    caixa_aberto = obter_caixa_aberto()

    # -------------------- POST: fechar o caixa --------------------
    if request.method == "POST":
        if caixa_aberto is None:
            flash("Não há caixa aberto para fechar.", "erro")
            return redirect(url_for("fechar_caixa"))

        bloqueio = bloqueio_caixa_de_outra_pessoa(caixa_aberto)
        if bloqueio:
            flash(bloqueio, "aviso")
            return redirect(url_for("fechar_caixa"))

        valor_contado = _converter_valor_monetario(
            request.form.get("valor_contado")
        )
        if valor_contado is None:
            flash(
                "Informe o dinheiro contado em reais (ex.: 350,00).",
                "erro",
            )
            return redirect(url_for("fechar_caixa"))

        observacao = request.form.get("observacao", "").strip()[:500]
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conexao = obter_conexao()

        try:
            resumo = obter_resumo_pagamento_caixa(
                caixa_aberto["aberto_em"], agora
            )
            total_vendas = round(
                sum(item["total"] for item in resumo), 2
            )
            total_dinheiro = round(
                sum(
                    item["total"]
                    for item in resumo
                    if item["forma"] == "Dinheiro"
                ),
                2,
            )
            quantidade_vendas = sum(
                item["quantidade"] for item in resumo
            )
            dinheiro_esperado = round(
                caixa_aberto["valor_inicial"] + total_dinheiro, 2
            )
            diferenca = round(valor_contado - dinheiro_esperado, 2)

            conexao.execute(
                """
                UPDATE caixas
                SET fechado_em = ?,
                    valor_contado = ?,
                    total_vendas = ?,
                    total_dinheiro = ?,
                    quantidade_vendas = ?,
                    diferenca = ?,
                    observacao = ?,
                    fechado_por = ?,
                    status = 'fechado'
                WHERE id = ? AND status = 'aberto'
                """,
                (
                    agora,
                    valor_contado,
                    total_vendas,
                    total_dinheiro,
                    quantidade_vendas,
                    diferenca,
                    observacao,
                    usuario_atual()["nome"] if usuario_atual() else None,
                    caixa_aberto["id"],
                ),
            )
            conexao.commit()
        except sqlite3.Error:
            conexao.rollback()
            app.logger.exception("Erro ao fechar o caixa.")
            flash("Não foi possível fechar o caixa. Tente novamente.", "erro")
            return redirect(url_for("fechar_caixa"))

        if diferenca > 0:
            flash(
                f"Caixa fechado. Sobra de {filtro_moeda(diferenca)}.",
                "aviso",
            )
        elif diferenca < 0:
            flash(
                f"Caixa fechado. Falta de {filtro_moeda(abs(diferenca))}.",
                "erro",
            )
        else:
            flash("Caixa fechado. O dinheiro confere exatamente.", "sucesso")

        return redirect(url_for("fechar_caixa"))

    # -------------------- GET: monta a tela --------------------
    resumo = []
    total_vendas = 0.0
    total_dinheiro = 0.0
    quantidade_vendas = 0
    dinheiro_esperado = 0.0

    if caixa_aberto is not None:
        try:
            resumo = obter_resumo_pagamento_caixa(caixa_aberto["aberto_em"])
        except sqlite3.Error:
            app.logger.exception(
                "Erro ao carregar o resumo do caixa aberto."
            )
            flash("Não foi possível carregar o resumo do caixa.", "erro")
            resumo = []

        total_vendas = round(sum(item["total"] for item in resumo), 2)
        total_dinheiro = round(
            sum(
                item["total"]
                for item in resumo
                if item["forma"] == "Dinheiro"
            ),
            2,
        )
        quantidade_vendas = sum(item["quantidade"] for item in resumo)
        dinheiro_esperado = round(
            caixa_aberto["valor_inicial"] + total_dinheiro, 2
        )

    historico = []
    try:
        # Histórico geral de fechamentos é só da administradora.
        if usuario_atual() and usuario_atual()["perfil"] == PERFIL_ADMIN:
            conexao = obter_conexao()
            historico = conexao.execute(
                """
                SELECT id, aberto_em, fechado_em, valor_inicial, valor_contado,
                       total_vendas, total_dinheiro, quantidade_vendas,
                       diferenca, observacao, operador, fechado_por
                FROM caixas
                WHERE status = 'fechado'
                ORDER BY fechado_em DESC, id DESC
                LIMIT 30
                """
            ).fetchall()
    except sqlite3.Error:
        app.logger.exception("Erro ao carregar o histórico de caixas.")
        flash("Não foi possível carregar o histórico de caixas.", "erro")
        historico = []

    return render_template(
        "fechar_caixa.html",
        caixa_aberto=caixa_aberto,
        resumo=resumo,
        total_vendas=total_vendas,
        total_dinheiro=total_dinheiro,
        quantidade_vendas=quantidade_vendas,
        dinheiro_esperado=dinheiro_esperado,
        total_fiado_receber=obter_total_fiado_receber(),
        historico=historico,
        data_atual=datetime.now().strftime("%d/%m/%Y"),
    )



# ============================================================
# 9. ESTATÍSTICAS E GRÁFICOS
# ============================================================

@app.route("/estatisticas")
def estatisticas():
    """Calcula dados para os gráficos e para os totais de período."""
    conexao = obter_conexao()

    periodo_info = resolver_periodo(
        request.args.get("periodo"),
        request.args.get("de"),
        request.args.get("ate"),
    )

    # Por padrão (sem filtro), mostra todo o histórico.
    if not request.args.get("periodo") and not request.args.get("de") and not request.args.get("ate"):
        periodo_info = resolver_periodo("todos", None, None)

    hoje = datetime.now().date()
    hoje_iso = hoje.strftime("%Y-%m-%d")

    # A semana começa na segunda-feira.
    inicio_semana = (hoje - timedelta(days=hoje.weekday())).strftime("%Y-%m-%d")
    inicio_mes = hoje.replace(day=1).strftime("%Y-%m-%d")

    clausula, params = montar_filtro_sql(periodo_info)

    try:
        # Total geral recebido: fiado aberto fica fora do caixa.
        total_geral = conexao.execute(
            f"SELECT COALESCE(SUM(valor_total), 0) AS total "
            f"FROM {SQL_RECEBIMENTOS} AS recebimentos"
        ).fetchone()["total"]
        total_vendas_registradas = conexao.execute(
            "SELECT COUNT(*) AS total FROM vendas"
        ).fetchone()["total"]

        total_hoje = obter_total_periodo(hoje_iso)
        total_semana = obter_total_periodo(inicio_semana)
        total_mes = obter_total_periodo(inicio_mes)

        # Pagamentos filtrados pelo período selecionado.
        # Gráfico por pagamento mostra o que foi recebido no período:
        # fiado aberto fica fora e fiado pago entra no dia do pagamento.
        clausula_recebimento = clausula.replace(
            "date(data)", "date(data_recebimento)"
        )
        sql_pag = f"""
            SELECT forma_pagamento,
                   COUNT(DISTINCT COALESCE(grupo_id, 'antiga-' || id))
                       AS quantidade,
                   COALESCE(SUM(valor_total), 0) AS total
            FROM {SQL_RECEBIMENTOS} AS recebimentos
        """
        if clausula_recebimento:
            sql_pag += " WHERE " + clausula_recebimento
        sql_pag += " GROUP BY forma_pagamento ORDER BY total DESC"
        pagamentos = conexao.execute(sql_pag, params).fetchall()

        # Produtos mais vendidos no período.
        sql_mv = """
            SELECT COALESCE(p.nome, 'Produto removido') AS nome,
                   SUM(v.quantidade) AS quantidade
            FROM vendas AS v
            LEFT JOIN produtos AS p ON p.id = v.produto_id
        """
        if clausula:
            sql_mv += " WHERE " + clausula.replace("date(data)", "date(v.data)")
        sql_mv += """
            GROUP BY v.produto_id, COALESCE(p.nome, 'Produto removido')
            ORDER BY quantidade DESC
            LIMIT 10
        """
        mais_vendidos = conexao.execute(sql_mv, params).fetchall()

        # Faturamento por produto no período.
        sql_fp = """
            SELECT COALESCE(p.nome, 'Produto removido') AS nome,
                   COALESCE(SUM(v.valor_total), 0) AS total
            FROM vendas AS v
            LEFT JOIN produtos AS p ON p.id = v.produto_id
        """
        if clausula:
            sql_fp += " WHERE " + clausula.replace("date(data)", "date(v.data)")
        sql_fp += """
            GROUP BY v.produto_id, COALESCE(p.nome, 'Produto removido')
            ORDER BY total DESC
            LIMIT 10
        """
        faturamento_produtos = conexao.execute(sql_fp, params).fetchall()

        # Total do período filtrado (para o indicador).
        sql_tp = (
            "SELECT COALESCE(SUM(valor_total), 0) AS total, "
            "COUNT(DISTINCT COALESCE(grupo_id, 'antiga-' || id)) "
            f"AS quantidade FROM {SQL_RECEBIMENTOS} AS recebimentos"
        )
        if clausula_recebimento:
            sql_tp += " WHERE " + clausula_recebimento
        tot_periodo = conexao.execute(sql_tp, params).fetchone()

    except sqlite3.Error:
        app.logger.exception("Erro ao carregar estatísticas.")
        flash("Não foi possível carregar as estatísticas.", "erro")
        total_geral = 0
        total_vendas_registradas = 0
        total_hoje = {"quantidade": 0, "total": 0}
        total_semana = {"quantidade": 0, "total": 0}
        total_mes = {"quantidade": 0, "total": 0}
        pagamentos = []
        mais_vendidos = []
        faturamento_produtos = []
        tot_periodo = {"total": 0, "quantidade": 0}

    # Organiza os pagamentos na ordem conhecida e inclui vendas antigas.
    pagamentos_por_forma = {
        forma: {"forma": forma, "quantidade": 0, "total": 0.0}
        for forma in FORMAS_PAGAMENTO
    }
    pagamentos_por_forma[FORMA_NAO_INFORMADA] = {
        "forma": FORMA_NAO_INFORMADA,
        "quantidade": 0,
        "total": 0.0,
    }

    for pagamento in pagamentos:
        forma = pagamento["forma_pagamento"] or FORMA_NAO_INFORMADA
        if forma not in pagamentos_por_forma:
            pagamentos_por_forma[forma] = {
                "forma": forma,
                "quantidade": 0,
                "total": 0.0,
            }
        pagamentos_por_forma[forma]["quantidade"] += pagamento["quantidade"]
        pagamentos_por_forma[forma]["total"] += pagamento["total"]

    # Nos gráficos de pizza, exibe apenas formas que tiveram faturamento.
    pagamentos_com_venda = [
        item for item in pagamentos_por_forma.values() if item["total"] > 0
    ]

    dados_graficos = {
        "pagamentos": {
            "labels": [item["forma"] for item in pagamentos_com_venda],
            "valores": [item["total"] for item in pagamentos_com_venda],
            "quantidades": [item["quantidade"] for item in pagamentos_com_venda],
            "cores": [
                CORES_PAGAMENTO.get(item["forma"], "#64748b")
                for item in pagamentos_com_venda
            ],
        },
        "mais_vendidos": {
            "labels": [item["nome"] for item in mais_vendidos],
            "valores": [item["quantidade"] for item in mais_vendidos],
        },
        "faturamento": {
            "labels": [item["nome"] for item in faturamento_produtos],
            "valores": [item["total"] for item in faturamento_produtos],
        },
    }

    tem_vendas_periodo = tot_periodo["total"] > 0

    return render_template(
        "estatisticas.html",
        total_geral=total_geral,
        total_hoje=total_hoje,
        total_semana=total_semana,
        total_mes=total_mes,
        pagamentos=pagamentos_com_venda,
        dados_graficos=dados_graficos,
        total_fiado_receber=obter_total_fiado_receber(),
        tem_vendas=total_vendas_registradas > 0,
        tem_vendas_periodo=tem_vendas_periodo,
        total_periodo=tot_periodo["total"],
        quantidade_periodo=tot_periodo["quantidade"],
        periodo=periodo_info,
    )


# ============================================================
# 10. ERROS E INICIALIZAÇÃO
# ============================================================

@app.errorhandler(404)
def pagina_nao_encontrada(erro):
    """Redireciona páginas inexistentes para a página inicial."""
    if request.path == "/favicon.ico":
        return "", 204

    flash("Página não encontrada. Você foi direcionado para a página inicial.", "aviso")
    return redirect(url_for("index"))


@app.errorhandler(405)
def metodo_nao_permitido(erro):
    """Redireciona acessos com método HTTP incorreto."""
    flash("Ação não permitida por esse caminho.", "erro")
    return redirect(url_for("index"))


# Cria/migra o banco ao iniciar, preservando os dados existentes.
with app.app_context():
    preparar_banco()


if __name__ == "__main__":
    # Em container, o host 0.0.0.0 expõe a porta fora do container.
    app.run(host="0.0.0.0", port=5000, debug=False)
