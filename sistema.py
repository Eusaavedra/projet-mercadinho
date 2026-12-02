# -*- coding: utf-8 -*-
"""
Sistema de Vendas e Estoque para um pequeno mercadinho.

Funcionalidades:
- Cadastro, listagem, busca, edição e exclusão de produtos.
- Controle de estoque com alerta para produtos com menos de 5 unidades.
- Registro de vendas com validação de estoque e baixa automática.
- Relatório com histórico de vendas e valor total arrecadado.

Os dados são salvos no arquivo "mercadinho.db", criado automaticamente
na mesma pasta deste script.
"""

import math
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


def configurar_saida_utf8():
    """
    Garante que os emojis sejam exibidos corretamente também no Windows.

    Em alguns terminais, a saída padrão usa cp1252 e não consegue representar
    emojis, causando erro. Reconfigurar para UTF-8 evita esse problema.
    """
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            # Se o terminal não permitir a troca, o programa continua normalmente.
            pass


configurar_saida_utf8()


# ============================================================
# 1. CONFIGURAÇÃO E BANCO DE DADOS
# ============================================================

# O banco fica na mesma pasta do sistema.py, independentemente de onde
# o programa for executado.
BASE_DIR = Path(__file__).resolve().parent
BANCO_DADOS = BASE_DIR / "banco" / "mercadinho.db"

# Quantidade mínima considerada saudável. Abaixo disso, o sistema alerta.
ESTOQUE_BAIXO = 5


@contextmanager
def conectar():
    """
    Abre uma conexão com o SQLite e garante o fechamento no final.

    O "with conectar() as conexao" faz commit automaticamente quando tudo
    dá certo e rollback quando ocorre algum erro. Isso evita dados pela metade.
    """
    conexao = sqlite3.connect(BANCO_DADOS)

    # Permite acessar as colunas pelo nome: produto["nome"], produto["id"] etc.
    conexao.row_factory = sqlite3.Row

    # Ativa a verificação das chaves estrangeiras no SQLite.
    conexao.execute("PRAGMA foreign_keys = ON")

    try:
        yield conexao
        conexao.commit()
    except Exception:
        conexao.rollback()
        raise
    finally:
        conexao.close()


def criar_tabelas():
    """Cria as tabelas do sistema caso elas ainda não existam."""
    with conectar() as conexao:
        # Tabela de produtos.
        conexao.execute(
            """
            CREATE TABLE IF NOT EXISTS produtos (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                nome        TEXT    NOT NULL,
                preco_custo REAL    NOT NULL CHECK (preco_custo >= 0),
                preco_venda REAL    NOT NULL CHECK (preco_venda >= 0),
                quantidade  INTEGER NOT NULL DEFAULT 0 CHECK (quantidade >= 0)
            )
            """
        )

        # Tabela de vendas.
        # ON DELETE RESTRICT impede excluir um produto que já possui vendas,
        # preservando assim o histórico dos relatórios.
        conexao.execute(
            """
            CREATE TABLE IF NOT EXISTS vendas (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                data        TEXT    NOT NULL,
                produto_id  INTEGER NOT NULL,
                quantidade  INTEGER NOT NULL CHECK (quantidade > 0),
                valor_total REAL    NOT NULL CHECK (valor_total >= 0),
                FOREIGN KEY (produto_id) REFERENCES produtos(id) ON DELETE RESTRICT
            )
            """
        )

        # Índice que deixa o relatório (ordenado por data) mais rápido.
        conexao.execute(
            "CREATE INDEX IF NOT EXISTS idx_vendas_data ON vendas(data DESC)"
        )


# ============================================================
# 2. FUNÇÕES AUXILIARES DE INTERFACE
# ============================================================

def formatar_moeda(valor):
    """Formata um número no padrão brasileiro: R$ 1.234,56."""
    texto = f"{valor:,.2f}"
    # Troca temporariamente a vírgula para acertar os separadores.
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def formatar_data(data_texto):
    """Converte a data do banco (AAAA-MM-DD HH:MM:SS) para DD/MM/AAAA HH:MM."""
    try:
        data = datetime.strptime(data_texto, "%Y-%m-%d %H:%M:%S")
        return data.strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        # Caso exista algum registro antigo em outro formato, mostra como está.
        return str(data_texto)


def encurtar(texto, limite):
    """Corta textos muito longos para manter as tabelas alinhadas."""
    if len(texto) <= limite:
        return texto
    return texto[: limite - 3] + "..."


def pausar():
    """Pausa a tela até o usuário pressionar ENTER."""
    input("\nPressione ENTER para voltar...")


def ler_inteiro(mensagem, minimo=None, maximo=None):
    """
    Lê um número inteiro e repete a pergunta enquanto a entrada for inválida.
    Também valida os limites mínimo e máximo, quando informados.
    """
    while True:
        texto = input(mensagem).strip()

        try:
            numero = int(texto)
        except ValueError:
            print("❌ Entrada inválida! Digite apenas números inteiros (ex.: 2).")
            continue

        if minimo is not None and numero < minimo:
            print(f"❌ O valor deve ser maior ou igual a {minimo}.")
            continue

        if maximo is not None and numero > maximo:
            print(f"❌ O valor deve ser menor ou igual a {maximo}.")
            continue

        return numero


def ler_decimal(mensagem, minimo=0.0):
    """
    Lê um número decimal (aceita vírgula ou ponto) e valida o valor mínimo.
    """
    while True:
        texto = input(mensagem).strip().replace(",", ".")

        try:
            numero = float(texto)
        except ValueError:
            print("❌ Entrada inválida! Digite um valor numérico (ex.: 12,50).")
            continue

        # Evita valores especiais como "nan" e "inf".
        if not math.isfinite(numero):
            print("❌ Digite um valor numérico válido.")
            continue

        if numero < minimo:
            print(f"❌ O valor deve ser maior ou igual a {formatar_moeda(minimo)}.")
            continue

        return numero


def ler_inteiro_opcional(mensagem, minimo=0):
    """
    Lê um inteiro, mas permite deixar em branco para manter o valor atual.
    Retorna None quando o usuário pressiona ENTER sem digitar nada.
    """
    while True:
        texto = input(mensagem).strip()

        if texto == "":
            return None

        try:
            numero = int(texto)
        except ValueError:
            print("❌ Entrada inválida! Digite apenas números inteiros.")
            continue

        if numero < minimo:
            print(f"❌ O valor deve ser maior ou igual a {minimo}.")
            continue

        return numero


def ler_decimal_opcional(mensagem, minimo=0.0):
    """
    Lê um decimal, mas permite deixar em branco para manter o valor atual.
    Retorna None quando o usuário pressiona ENTER sem digitar nada.
    """
    while True:
        texto = input(mensagem).strip()

        if texto == "":
            return None

        texto = texto.replace(",", ".")

        try:
            numero = float(texto)
        except ValueError:
            print("❌ Entrada inválida! Digite um valor numérico (ex.: 12,50).")
            continue

        if not math.isfinite(numero):
            print("❌ Digite um valor numérico válido.")
            continue

        if numero < minimo:
            print(f"❌ O valor deve ser maior ou igual a {formatar_moeda(minimo)}.")
            continue

        return numero


def confirmar(mensagem):
    """Retorna True somente se o usuário responder 's' ou 'sim'."""
    resposta = input(f"{mensagem} (s/N): ").strip().lower()
    return resposta in ("s", "sim")


def obter_produtos():
    """Busca todos os produtos em ordem alfabética."""
    with conectar() as conexao:
        return conexao.execute(
            """
            SELECT id, nome, preco_custo, preco_venda, quantidade
            FROM produtos
            ORDER BY nome COLLATE NOCASE
            """
        ).fetchall()


def obter_produto(produto_id):
    """Busca um produto específico pelo ID. Retorna None se não existir."""
    with conectar() as conexao:
        return conexao.execute(
            """
            SELECT id, nome, preco_custo, preco_venda, quantidade
            FROM produtos
            WHERE id = ?
            """,
            (produto_id,),
        ).fetchone()


def exibir_produtos(produtos):
    """Imprime uma tabela formatada com a lista de produtos recebida."""
    print("\n" + "-" * 84)
    print(
        f"{'ID':<5} {'NOME':<30} {'CUSTO':>12} {'VENDA':>12} "
        f"{'QTD':>6}  {'STATUS'}"
    )
    print("-" * 84)

    for produto in produtos:
        nome = encurtar(produto["nome"], 30)
        status = "⚠️  BAIXO" if produto["quantidade"] < ESTOQUE_BAIXO else "✅ OK"

        print(
            f"{produto['id']:<5} "
            f"{nome:<30} "
            f"{formatar_moeda(produto['preco_custo']):>12} "
            f"{formatar_moeda(produto['preco_venda']):>12} "
            f"{produto['quantidade']:>6}  "
            f"{status}"
        )

    print("-" * 84)


def exibir_alerta_estoque_baixo():
    """
    Mostra um alerta no menu para todos os produtos com menos de 5 unidades.
    Se não houver nenhum, não imprime nada.
    """
    with conectar() as conexao:
        produtos = conexao.execute(
            """
            SELECT nome, quantidade
            FROM produtos
            WHERE quantidade < ?
            ORDER BY quantidade ASC, nome COLLATE NOCASE
            """,
            (ESTOQUE_BAIXO,),
        ).fetchall()

    if not produtos:
        return

    print("\n⚠️  ALERTA DE ESTOQUE BAIXO (menos de 5 unidades):")
    for produto in produtos:
        print(f"   • {produto['nome']} — {produto['quantidade']} unidade(s)")


# ============================================================
# 3. MÓDULO DE PRODUTOS
# ============================================================

def cadastrar_produto():
    """Solicita os dados e insere um novo produto no banco."""
    print("\n📦 CADASTRAR PRODUTO")
    print("-" * 60)

    # O nome é obrigatório.
    nome = input("Nome do produto: ").strip()
    while not nome:
        print("❌ O nome do produto não pode ficar vazio.")
        nome = input("Nome do produto: ").strip()

    preco_custo = ler_decimal("Preço de custo (R$): ", 0)
    preco_venda = ler_decimal("Preço de venda (R$): ", 0)

    if preco_venda < preco_custo:
        print("⚠️  Atenção: o preço de venda está abaixo do preço de custo.")

    quantidade = ler_inteiro("Quantidade inicial: ", 0)

    with conectar() as conexao:
        cursor = conexao.execute(
            """
            INSERT INTO produtos (nome, preco_custo, preco_venda, quantidade)
            VALUES (?, ?, ?, ?)
            """,
            (nome, preco_custo, preco_venda, quantidade),
        )
        produto_id = cursor.lastrowid

    print(f"\n✅ Produto cadastrado com sucesso! ID: {produto_id}")
    print(f"   {nome} | Estoque inicial: {quantidade} unidade(s)")

    if quantidade < ESTOQUE_BAIXO:
        print("⚠️  Este produto já está com estoque baixo.")

    pausar()


def listar_produtos():
    """Mostra todos os produtos cadastrados."""
    print("\n📋 LISTA DE PRODUTOS")
    produtos = obter_produtos()

    if not produtos:
        print("\n📭 Nenhum produto cadastrado ainda.")
    else:
        exibir_produtos(produtos)
        print(f"\nTotal de produtos cadastrados: {len(produtos)}")

    pausar()


def buscar_produto():
    """Busca produtos cujo nome contenha o texto informado."""
    print("\n🔎 BUSCAR PRODUTO")
    termo = input("Digite parte do nome do produto: ").strip()

    if not termo:
        print("❌ Digite algum texto para realizar a busca.")
        pausar()
        return

    # O LIKE com COLLATE NOCASE ignora diferenças entre maiúsculas e minúsculas.
    with conectar() as conexao:
        produtos = conexao.execute(
            """
            SELECT id, nome, preco_custo, preco_venda, quantidade
            FROM produtos
            WHERE nome LIKE ? COLLATE NOCASE
            ORDER BY nome COLLATE NOCASE
            """,
            (f"%{termo}%",),
        ).fetchall()

    if produtos:
        print(f"\n🔎 Resultados para '{termo}':")
        exibir_produtos(produtos)
    else:
        print(f"\n📭 Nenhum produto encontrado com o termo '{termo}'.")

    pausar()


def editar_produto():
    """Permite alterar nome, preços e quantidade de um produto existente."""
    print("\n✏️  EDITAR PRODUTO")
    produtos = obter_produtos()

    if not produtos:
        print("\n📭 Nenhum produto cadastrado para editar.")
        pausar()
        return

    exibir_produtos(produtos)
    produto_id = ler_inteiro("\nID do produto que deseja editar: ", 1)
    produto = obter_produto(produto_id)

    if produto is None:
        print("❌ Produto não encontrado. Confira o ID informado.")
        pausar()
        return

    print(f"\nEditando: {produto['nome']}")
    print("Dica: pressione ENTER sem digitar nada para manter o valor atual.")

    # Nome: em branco mantém o valor atual.
    novo_nome = input(f"Nome [{produto['nome']}]: ").strip()
    if not novo_nome:
        novo_nome = produto["nome"]

    # Preços e quantidade: None significa "manter o valor atual".
    novo_custo = ler_decimal_opcional(
        f"Preço de custo [{formatar_moeda(produto['preco_custo'])}]: ", 0
    )
    if novo_custo is None:
        novo_custo = produto["preco_custo"]

    novo_preco_venda = ler_decimal_opcional(
        f"Preço de venda [{formatar_moeda(produto['preco_venda'])}]: ", 0
    )
    if novo_preco_venda is None:
        novo_preco_venda = produto["preco_venda"]

    nova_quantidade = ler_inteiro_opcional(
        f"Quantidade em estoque [{produto['quantidade']}]: ", 0
    )
    if nova_quantidade is None:
        nova_quantidade = produto["quantidade"]

    if novo_preco_venda < novo_custo:
        print("⚠️  Atenção: o preço de venda está abaixo do preço de custo.")

    with conectar() as conexao:
        conexao.execute(
            """
            UPDATE produtos
            SET nome = ?, preco_custo = ?, preco_venda = ?, quantidade = ?
            WHERE id = ?
            """,
            (novo_nome, novo_custo, novo_preco_venda, nova_quantidade, produto_id),
        )

    print(f"\n✅ Produto ID {produto_id} atualizado com sucesso!")

    if nova_quantidade < ESTOQUE_BAIXO:
        print("⚠️  Este produto está com estoque baixo.")

    pausar()


def excluir_produto():
    """Exclui um produto após confirmação do usuário."""
    print("\n🗑️  EXCLUIR PRODUTO")
    produtos = obter_produtos()

    if not produtos:
        print("\n📭 Nenhum produto cadastrado para excluir.")
        pausar()
        return

    exibir_produtos(produtos)
    produto_id = ler_inteiro("\nID do produto que deseja excluir: ", 1)
    produto = obter_produto(produto_id)

    if produto is None:
        print("❌ Produto não encontrado. Confira o ID informado.")
        pausar()
        return

    print(f"\nProduto selecionado: {produto['nome']} (ID {produto_id})")
    print(f"Estoque atual: {produto['quantidade']} unidade(s)")

    if not confirmar(f"Tem certeza que deseja excluir '{produto['nome']}'?"):
        print("\nℹ️  Exclusão cancelada. Nenhum dado foi alterado.")
        pausar()
        return

    try:
        with conectar() as conexao:
            conexao.execute("DELETE FROM produtos WHERE id = ?", (produto_id,))

        print(f"\n✅ Produto '{produto['nome']}' excluído com sucesso!")

    except sqlite3.IntegrityError:
        # A chave estrangeira impede apagar produtos que aparecem em vendas.
        print("\n❌ Não é possível excluir este produto.")
        print("   Existem vendas registradas para ele, e o histórico precisa")
        print("   ser mantido para os relatórios.")

    pausar()


# ============================================================
# 4. MÓDULO DE VENDAS
# ============================================================

def realizar_venda():
    """Registra uma venda, valida o estoque e dá baixa no produto."""
    print("\n🛒 REALIZAR VENDA")

    # Mostra apenas produtos que possuem estoque disponível.
    with conectar() as conexao:
        produtos = conexao.execute(
            """
            SELECT id, nome, preco_custo, preco_venda, quantidade
            FROM produtos
            WHERE quantidade > 0
            ORDER BY nome COLLATE NOCASE
            """
        ).fetchall()

    if not produtos:
        print("\n📭 Não há produtos com estoque disponível para venda.")
        pausar()
        return

    exibir_produtos(produtos)
    produto_id = ler_inteiro("\nID do produto a vender: ", 1)
    produto = obter_produto(produto_id)

    if produto is None:
        print("❌ Produto não encontrado. Confira o ID informado.")
        pausar()
        return

    if produto["quantidade"] <= 0:
        print(f"❌ O produto '{produto['nome']}' está sem estoque.")
        pausar()
        return

    print(f"\nProduto: {produto['nome']}")
    print(f"Preço unitário: {formatar_moeda(produto['preco_venda'])}")
    print(f"Estoque disponível: {produto['quantidade']} unidade(s)")

    quantidade = ler_inteiro("Quantidade a vender: ", 1)

    if quantidade > produto["quantidade"]:
        print(
            f"\n❌ Estoque insuficiente! O produto possui apenas "
            f"{produto['quantidade']} unidade(s)."
        )
        pausar()
        return

    # Calcula o total com base no preço de venda atual.
    valor_total = round(produto["preco_venda"] * quantidade, 2)
    data_venda = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        with conectar() as conexao:
            # BEGIN IMMEDIATE reserva a escrita. Assim, a conferência de estoque
            # e a baixa acontecem juntas, sem risco de vender além do disponível.
            conexao.execute("BEGIN IMMEDIATE")

            produto_atual = conexao.execute(
                "SELECT nome, quantidade FROM produtos WHERE id = ?",
                (produto_id,),
            ).fetchone()

            if produto_atual is None:
                raise ValueError("Produto não encontrado. A venda foi cancelada.")

            if quantidade > produto_atual["quantidade"]:
                raise ValueError(
                    "O estoque mudou e não é mais suficiente. A venda foi cancelada."
                )

            # Baixa no estoque.
            conexao.execute(
                """
                UPDATE produtos
                SET quantidade = quantidade - ?
                WHERE id = ?
                """,
                (quantidade, produto_id),
            )

            # Registra a venda.
            cursor = conexao.execute(
                """
                INSERT INTO vendas (data, produto_id, quantidade, valor_total)
                VALUES (?, ?, ?, ?)
                """,
                (data_venda, produto_id, quantidade, valor_total),
            )
            venda_id = cursor.lastrowid
            estoque_restante = produto_atual["quantidade"] - quantidade

    except ValueError as erro:
        print(f"\n❌ {erro}")
        pausar()
        return

    # Resumo da venda.
    print("\n" + "=" * 60)
    print("✅ VENDA REALIZADA COM SUCESSO!")
    print("=" * 60)
    print(f"🧾 Venda nº: {venda_id}")
    print(f"📦 Produto: {produto['nome']}")
    print(f"🔢 Quantidade: {quantidade}")
    print(f"🏷️  Preço unitário: {formatar_moeda(produto['preco_venda'])}")
    print(f"💰 Valor total: {formatar_moeda(valor_total)}")
    print(f"📅 Data: {formatar_data(data_venda)}")
    print(f"📉 Estoque restante: {estoque_restante} unidade(s)")
    print("=" * 60)

    if estoque_restante < ESTOQUE_BAIXO:
        print(
            f"⚠️  Estoque baixo: restam apenas {estoque_restante} "
            f"unidade(s) de {produto['nome']}."
        )

    pausar()


# ============================================================
# 5. MÓDULO DE RELATÓRIOS
# ============================================================

def exibir_relatorio_vendas():
    """Mostra o histórico completo de vendas e o valor total arrecadado."""
    print("\n📊 RELATÓRIO DE VENDAS")

    with conectar() as conexao:
        # O JOIN traz o nome do produto e a ordenação deixa a venda mais
        # recente no topo. O id também é usado para desempatar datas iguais.
        vendas = conexao.execute(
            """
            SELECT v.id, v.data, p.nome AS produto, v.quantidade, v.valor_total
            FROM vendas AS v
            JOIN produtos AS p ON p.id = v.produto_id
            ORDER BY v.data DESC, v.id DESC
            """
        ).fetchall()

        total_geral = conexao.execute(
            "SELECT COALESCE(SUM(valor_total), 0) AS total FROM vendas"
        ).fetchone()["total"]

    if not vendas:
        print("\n📭 Nenhuma venda registrada até o momento.")
        pausar()
        return

    print("\n" + "-" * 84)
    print(
        f"{'ID':<5} {'DATA':<18} {'PRODUTO':<32} {'QTD':>5} {'VALOR':>14}"
    )
    print("-" * 84)

    for venda in vendas:
        nome = encurtar(venda["produto"], 32)
        print(
            f"{venda['id']:<5} "
            f"{formatar_data(venda['data']):<18} "
            f"{nome:<32} "
            f"{venda['quantidade']:>5} "
            f"{formatar_moeda(venda['valor_total']):>14}"
        )

    print("-" * 84)
    print(f"🧾 Quantidade de vendas: {len(vendas)}")
    print(f"💰 Valor total de vendas: {formatar_moeda(total_geral)}")

    pausar()


# ============================================================
# 6. MENU PRINCIPAL E EXECUÇÃO DO SISTEMA
# ============================================================

def exibir_menu_principal():
    """Mostra o menu, o alerta de estoque baixo e retorna a opção escolhida."""
    print("\n" + "=" * 62)
    print("🛒  MERCADINHO — SISTEMA DE VENDAS E ESTOQUE")
    print("=" * 62)

    # O alerta aparece sempre que o menu é aberto.
    exibir_alerta_estoque_baixo()

    print("\n📦 PRODUTOS")
    print("  1 - Cadastrar produto")
    print("  2 - Listar produtos")
    print("  3 - Buscar produto por nome")
    print("  4 - Editar produto")
    print("  5 - Excluir produto")

    print("\n🛒 VENDAS")
    print("  6 - Realizar venda")

    print("\n📊 RELATÓRIOS")
    print("  7 - Histórico de vendas e total arrecadado")

    print("\n  0 - Sair")
    print("=" * 62)

    return ler_inteiro("👉 Escolha uma opção: ", 0, 7)


def main():
    """Cria o banco e mantém o menu principal em execução."""
    try:
        criar_tabelas()

        while True:
            try:
                opcao = exibir_menu_principal()

                if opcao == 1:
                    cadastrar_produto()
                elif opcao == 2:
                    listar_produtos()
                elif opcao == 3:
                    buscar_produto()
                elif opcao == 4:
                    editar_produto()
                elif opcao == 5:
                    excluir_produto()
                elif opcao == 6:
                    realizar_venda()
                elif opcao == 7:
                    exibir_relatorio_vendas()
                elif opcao == 0:
                    print("\n👋 Obrigado por usar o sistema. Até logo!")
                    break

            except sqlite3.Error as erro:
                # Erros de banco não encerram o programa; voltam ao menu.
                print(f"\n❌ Erro no banco de dados: {erro}")
                pausar()

    except (KeyboardInterrupt, EOFError):
        # Ctrl+C ou fim inesperado da entrada encerram de forma amigável.
        print("\n\n👋 Sistema encerrado. Até logo!")
    except sqlite3.Error as erro:
        print(f"\n❌ Não foi possível acessar o banco de dados: {erro}")


if __name__ == "__main__":
    main()
