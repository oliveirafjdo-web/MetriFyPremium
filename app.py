import os
import io
import sqlite3
from datetime import datetime

import pandas as pd
from flask import Flask, render_template, request, redirect, flash, send_file

app = Flask(__name__)
app.secret_key = "metrify"

DB = "database.db"


def db():
    return sqlite3.connect(DB)


def init():
    con = db()
    c = con.cursor()

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS produtos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku TEXT UNIQUE,
            titulo TEXT,
            estoque INTEGER DEFAULT 0,
            custo_unitario REAL DEFAULT 0
        )
    """
    )
    try:
        c.execute("ALTER TABLE produtos ADD COLUMN custo_unitario REAL DEFAULT 0")
    except sqlite3.OperationalError:
        pass

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS vendas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku TEXT,
            titulo TEXT,
            quantidade INTEGER,
            receita REAL,
            comissao REAL,
            preco_medio REAL
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS estoque_mov (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sku TEXT,
            data TEXT,
            tipo TEXT,
            quantidade REAL,
            obs TEXT
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            imposto_pct REAL DEFAULT 5.0,
            despesa_pct REAL DEFAULT 3.5
        )
    """
    )
    c.execute("SELECT COUNT(*) FROM settings WHERE id = 1")
    if c.fetchone()[0] == 0:
        c.execute(
            "INSERT INTO settings (id, imposto_pct, despesa_pct) VALUES (1, 5.0, 3.5)"
        )

    con.commit()
    con.close()


init()


def get_settings():
    con = db()
    c = con.cursor()
    c.execute("SELECT imposto_pct, despesa_pct FROM settings WHERE id = 1")
    row = c.fetchone()
    con.close()
    if not row:
        return {"imposto_pct": 5.0, "despesa_pct": 3.5}
    return {"imposto_pct": row[0] or 0.0, "despesa_pct": row[1] or 0.0}


def calcular_metricas_produtos():
    cfg = get_settings()
    imposto_pct = cfg["imposto_pct"] / 100.0
    despesa_pct = cfg["despesa_pct"] / 100.0

    con = db()
    c = con.cursor()
    c.execute(
        """
        SELECT sku,
               titulo,
               SUM(quantidade) AS qtd,
               SUM(receita)   AS receita,
               SUM(comissao)  AS comissao,
               AVG(preco_medio) AS preco_med
        FROM vendas
        GROUP BY sku, titulo
    """
    )
    rows = c.fetchall()

    c.execute("SELECT sku, IFNULL(custo_unitario,0), IFNULL(estoque,0) FROM produtos")
    custos_raw = c.fetchall()
    con.close()

    custos = {r[0]: r[1] for r in custos_raw}
    estoques = {r[0]: r[2] for r in custos_raw}

    dados = []
    total_qtd = 0
    total_receita = 0
    total_comissao = 0
    total_imposto = 0
    total_despesa = 0
    total_custo_total = 0
    total_lucro = 0

    for r in rows:
        sku, titulo, qtd, receita, comissao, preco_med = r
        qtd = qtd or 0
        receita = receita or 0
        comissao = comissao or 0
        preco_med = preco_med or 0

        custo_unit = custos.get(sku, 0) or 0
        custo_total = custo_unit * qtd

        imposto = receita * imposto_pct
        base_liquida = max(receita - comissao, 0)
        despesa = base_liquida * despesa_pct

        lucro = receita - (comissao + imposto + despesa + custo_total)

        margem_pct = (lucro / receita * 100.0) if receita > 0 else 0.0
        ticket_medio = (receita / qtd) if qtd > 0 else 0.0

        dados.append(
            {
                "sku": sku,
                "titulo": titulo,
                "qtd": qtd,
                "receita": receita,
                "comissao": comissao,
                "imposto": imposto,
                "despesa": despesa,
                "custo_unit": custo_unit,
                "custo_total": custo_total,
                "lucro": lucro,
                "preco_med": preco_med,
                "margem_pct": margem_pct,
                "ticket_medio": ticket_medio,
                "estoque_atual": estoques.get(sku, 0),
            }
        )

        total_qtd += qtd
        total_receita += receita
        total_comissao += comissao
        total_imposto += imposto
        total_despesa += despesa
        total_custo_total += custo_total
        total_lucro += lucro

    dados_ordenados = sorted(dados, key=lambda d: d["lucro"], reverse=True)
    lucro_total_positivo = sum(d["lucro"] for d in dados_ordenados if d["lucro"] > 0)

    acumulado = 0.0
    for d in dados_ordenados:
        if lucro_total_positivo <= 0 or d["lucro"] <= 0:
            d["abc"] = "C"
            continue
        acumulado += d["lucro"]
        frac = acumulado / lucro_total_positivo
        if frac <= 0.7:
            d["abc"] = "A"
        elif frac <= 0.9:
            d["abc"] = "B"
        else:
            d["abc"] = "C"

    mapa_abc = {d["sku"]: d["abc"] for d in dados_ordenados}
    for d in dados:
        d["abc"] = mapa_abc.get(d["sku"], "C")

    margem_media_pct = (total_lucro / total_receita * 100.0) if total_receita > 0 else 0.0
    ticket_medio_global = (total_receita / total_qtd) if total_qtd > 0 else 0.0

    totais = {
        "qtd": total_qtd,
        "receita": total_receita,
        "comissao": total_comissao,
        "imposto": total_imposto,
        "despesa": total_despesa,
        "custo_total": total_custo_total,
        "lucro": total_lucro,
        "margem_media_pct": margem_media_pct,
        "ticket_medio_global": ticket_medio_global,
    }

    dados = sorted(dados, key=lambda d: d["lucro"], reverse=True)

    return dados, totais, cfg


@app.route("/")
def dashboard():
    con = db()
    c = con.cursor()
    c.execute("SELECT COUNT(*), IFNULL(SUM(estoque), 0) FROM produtos")
    total_produtos, estoque_total = c.fetchone()
    c.execute("SELECT IFNULL(SUM(receita), 0), IFNULL(SUM(comissao), 0) FROM vendas")
    receita_total, comissao_total = c.fetchone()
    con.close()

    dados, totais, cfg = calcular_metricas_produtos()

    total_lucro = totais["lucro"]
    margem_media_pct = totais["margem_media_pct"]
    ticket_medio_global = totais["ticket_medio_global"]

    produto_mais_vendido = max(dados, key=lambda d: d["qtd"]) if dados else None
    produto_maior_lucro = max(dados, key=lambda d: d["lucro"]) if dados else None
    produto_pior_margem = min(dados, key=lambda d: d["margem_pct"]) if dados else None

    top5 = dados[:5]
    chart_labels = [d["titulo"] for d in top5]
    chart_lucros = [round(d["lucro"], 2) for d in top5]

    abc_contagem = {"A": 0, "B": 0, "C": 0}
    for d in dados:
        abc_contagem[d["abc"]] = abc_contagem.get(d["abc"], 0) + 1

    return render_template(
        "dashboard.html",
        total_produtos=total_produtos,
        estoque_total=estoque_total,
        receita_total=receita_total,
        comissao_total=comissao_total,
        total_lucro=total_lucro,
        margem_media_pct=margem_media_pct,
        ticket_medio_global=ticket_medio_global,
        produto_mais_vendido=produto_mais_vendido,
        produto_maior_lucro=produto_maior_lucro,
        produto_pior_margem=produto_pior_margem,
        chart_labels=chart_labels,
        chart_lucros=chart_lucros,
        abc_contagem=abc_contagem,
    )


@app.route("/produtos")
def produtos():
    con = db()
    c = con.cursor()
    c.execute("SELECT id, sku, titulo, estoque, IFNULL(custo_unitario,0) FROM produtos ORDER BY titulo")
    dados = c.fetchall()
    con.close()
    return render_template("produtos.html", produtos=dados)


@app.route("/add_produto", methods=["POST"])
def add_produto():
    sku = request.form["sku"].strip()
    titulo = request.form["titulo"].strip()
    est = int(request.form.get("estoque") or 0)
    custo_raw = request.form.get("custo_unitario") or "0"

    try:
        custo_unitario = float(str(custo_raw).replace(",", "."))
    except ValueError:
        custo_unitario = 0.0

    if not sku:
        flash("SKU é obrigatório", "danger")
        return redirect("/produtos")

    con = db()
    c = con.cursor()
    try:
        c.execute(
            "INSERT INTO produtos (sku, titulo, estoque, custo_unitario) VALUES (?, ?, ?, ?)",
            (sku, titulo, est, custo_unitario),
        )
        con.commit()
        flash("Produto cadastrado", "success")
    except sqlite3.IntegrityError:
        flash("SKU já existe, ajuste o produto existente.", "warning")
    finally:
        con.close()

    return redirect("/produtos")


@app.route("/produto/<int:id>/editar", methods=["GET", "POST"])
def produto_editar(id):
    con = db()
    c = con.cursor()

    if request.method == "POST":
        sku = request.form["sku"].strip()
        titulo = request.form["titulo"].strip()
        estoque = int(request.form.get("estoque") or 0)
        custo_raw = request.form.get("custo_unitario") or "0"

        try:
            custo_unitario = float(str(custo_raw).replace(",", "."))
        except ValueError:
            custo_unitario = 0.0

        try:
            c.execute(
                "UPDATE produtos SET sku = ?, titulo = ?, estoque = ?, custo_unitario = ? WHERE id = ?",
                (sku, titulo, estoque, custo_unitario, id),
            )
            con.commit()
            flash("Produto atualizado com sucesso.", "success")
        except sqlite3.IntegrityError:
            flash("Já existe outro produto com esse SKU.", "danger")
        finally:
            con.close()

        return redirect("/produtos")

    c.execute("SELECT id, sku, titulo, estoque, IFNULL(custo_unitario,0) FROM produtos WHERE id = ?", (id,))
    produto = c.fetchone()
    con.close()

    if not produto:
        flash("Produto não encontrado.", "danger")
        return redirect("/produtos")

    return render_template("produto_editar.html", produto=produto)


@app.route("/produto/<int:id>/deletar", methods=["POST"])
def produto_deletar(id):
    con = db()
    c = con.cursor()
    c.execute("DELETE FROM produtos WHERE id = ?", (id,))
    con.commit()
    con.close()
    flash("Produto excluído.", "warning")
    return redirect("/produtos")


@app.route("/estoque", methods=["GET"])
def estoque_page():
    con = db()
    c = con.cursor()
    c.execute("SELECT id, sku, titulo, estoque FROM produtos ORDER BY titulo")
    produtos = c.fetchall()

    c.execute(
        """
        SELECT sku, data, tipo, quantidade, obs 
        FROM estoque_mov
        ORDER BY id DESC
        LIMIT 50
    """
    )
    movs = c.fetchall()

    con.close()
    return render_template("estoque.html", produtos=produtos, movs=movs)


@app.route("/estoque/movimento", methods=["POST"])
def estoque_movimento():
    sku = request.form["sku"].strip()
    tipo = request.form["tipo"]
    qtd_raw = request.form.get("quantidade") or "0"
    obs = request.form.get("obs", "").strip()
    nova_qtd_raw = request.form.get("nova_qtd") or ""

    try:
        quantidade = float(str(qtd_raw).replace(",", ".")) if qtd_raw else 0
    except ValueError:
        quantidade = 0

    con = db()
    c = con.cursor()

    c.execute("SELECT estoque FROM produtos WHERE sku = ?", (sku,))
    row = c.fetchone()
    if not row:
        con.close()
        flash("SKU não encontrado.", "danger")
        return redirect("/estoque")

    estoque_atual = row[0] or 0
    data_hoje = datetime.now().strftime("%Y-%m-%d")

    if tipo in ("entrada", "saida"):
        if quantidade <= 0:
            con.close()
            flash("Quantidade deve ser maior que zero.", "danger")
            return redirect("/estoque")

        if tipo == "entrada":
            novo_estoque = estoque_atual + quantidade
        else:
            novo_estoque = estoque_atual - quantidade

        c.execute(
            "UPDATE produtos SET estoque = ? WHERE sku = ?", (novo_estoque, sku)
        )
        c.execute(
            """
            INSERT INTO estoque_mov (sku, data, tipo, quantidade, obs)
            VALUES (?, ?, ?, ?, ?)
        """
            ,
            (sku, data_hoje, tipo, quantidade, obs),
        )
        con.commit()
        con.close()
        flash("Movimentação registrada.", "success")
        return redirect("/estoque")

    elif tipo == "ajuste":
        if not nova_qtd_raw:
            con.close()
            flash("Informe a nova quantidade para ajuste.", "danger")
            return redirect("/estoque")

        try:
            nova_qtd = float(str(nova_qtd_raw).replace(",", "."))
        except ValueError:
            con.close()
            flash("Nova quantidade inválida.", "danger")
            return redirect("/estoque")

        diff = nova_qtd - estoque_atual
        if abs(diff) < 0.0001:
            con.close()
            flash("Estoque já está na quantidade informada.", "info")
            return redirect("/estoque")

        c.execute("UPDATE produtos SET estoque = ? WHERE sku = ?", (nova_qtd, sku))
        c.execute(
            """
            INSERT INTO estoque_mov (sku, data, tipo, quantidade, obs)
            VALUES (?, ?, ?, ?, ?)
        """
            ,
            (sku, data_hoje, "ajuste", diff, obs),
        )
        con.commit()
        con.close()
        flash("Ajuste de estoque aplicado.", "success")
        return redirect("/estoque")

    else:
        con.close()
        flash("Tipo de movimentação inválido.", "danger")
        return redirect("/estoque")


@app.route("/exportar_template")
def exportar_template():
    cols = ["SKU", "Titulo", "Quantidade", "Receita", "Comissao", "PrecoMedio", "CustoUnitarioOpcional"]
    df = pd.DataFrame(columns=cols)
    buf = io.BytesIO()
    df.to_excel(buf, index=False, sheet_name="Template")
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name="template_consolidacao.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route("/importar", methods=["GET", "POST"])
def importar():
    if request.method == "POST":
        if "arquivo" not in request.files:
            flash("Nenhum arquivo enviado.", "danger")
            return redirect("/importar")

        arq = request.files["arquivo"]

        try:
            df = pd.read_excel(arq)
        except Exception as e:
            flash(f"Erro ao ler a planilha: {e}", "danger")
            return redirect("/importar")

        colunas_esperadas = {"SKU", "Titulo", "Quantidade", "Receita", "Comissao"}
        if not colunas_esperadas.issubset(df.columns):
            flash("Planilha inválida. Use o template gerado pelo sistema.", "danger")
            return redirect("/importar")

        con = db()
        c = con.cursor()

        tem_custo_col = "CustoUnitarioOpcional" in df.columns

        for _, r in df.iterrows():
            sku = str(r["SKU"]).strip()
            titulo = str(r["Titulo"]).strip()
            qtd = int(r["Quantidade"] or 0)
            receita = float(r["Receita"] or 0)
            comissao = float(r["Comissao"] or 0)
            preco_medio = float(r.get("PrecoMedio", 0) or 0)

            if not sku or qtd <= 0:
                continue

            custo_unit_import = 0.0
            if tem_custo_col:
                try:
                    custo_unit_import = float(str(r.get("CustoUnitarioOpcional", 0) or 0))
                except ValueError:
                    custo_unit_import = 0.0

            c.execute("SELECT id FROM produtos WHERE sku = ?", (sku,))
            row = c.fetchone()
            if not row:
                c.execute(
                    "INSERT INTO produtos (sku, titulo, estoque, custo_unitario) VALUES (?, ?, ?, ?)",
                    (sku, titulo, 0, custo_unit_import),
                )
            else:
                if titulo:
                    c.execute(
                        "UPDATE produtos SET titulo = ? WHERE sku = ?", (titulo, sku)
                    )
                if tem_custo_col and custo_unit_import > 0:
                    c.execute(
                        "UPDATE produtos SET custo_unitario = ? WHERE sku = ?",
                        (custo_unit_import, sku),
                    )

            c.execute(
                """
                INSERT INTO vendas (sku, titulo, quantidade, receita, comissao, preco_medio)
                VALUES (?, ?, ?, ?, ?, ?)
            """
                ,
                (sku, titulo, qtd, receita, comissao, preco_medio),
            )

            c.execute(
                "UPDATE produtos SET estoque = IFNULL(estoque,0) - ? WHERE sku = ?",
                (qtd, sku),
            )

            data_hoje = datetime.now().strftime("%Y-%m-%d")
            c.execute(
                """
                INSERT INTO estoque_mov (sku, data, tipo, quantidade, obs)
                VALUES (?, ?, ?, ?, ?)
            """
                ,
                (sku, data_hoje, "saida", qtd, "Venda importada"),
            )

        con.commit()
        con.close()

        flash(
            "Importação concluída, vendas registradas e estoque atualizado.", "success"
        )
        return redirect("/importar")

    return render_template("importar.html")


@app.route("/configuracoes", methods=["GET", "POST"])
def configuracoes():
    if request.method == "POST":
        imposto_pct = float(request.form.get("imposto_pct") or 0)
        despesa_pct = float(request.form.get("despesa_pct") or 0)

        con = db()
        c = con.cursor()
        c.execute(
            "UPDATE settings SET imposto_pct = ?, despesa_pct = ? WHERE id = 1",
            (imposto_pct, despesa_pct),
        )
        con.commit()
        con.close()
        flash("Configurações salvas.", "success")
        return redirect("/configuracoes")

    cfg = get_settings()
    return render_template(
        "configuracoes.html",
        imposto_pct=cfg["imposto_pct"],
        despesa_pct=cfg["despesa_pct"],
    )


@app.route("/relatorio")
def relatorio():
    dados, totais, cfg = calcular_metricas_produtos()
    return render_template("relatorio.html", dados=dados, totais=totais, cfg=cfg)


@app.route("/exportar_relatorio")
def exportar_relatorio():
    dados, totais, cfg = calcular_metricas_produtos()
    registros = []
    for d in dados:
        registros.append(
            {
                "SKU": d["sku"],
                "Titulo": d["titulo"],
                "Quantidade": d["qtd"],
                "Receita": d["receita"],
                "Comissao": d["comissao"],
                "Imposto": d["imposto"],
                "Despesas": d["despesa"],
                "CustoUnitario": d["custo_unit"],
                "CustoTotal": d["custo_total"],
                "Lucro": d["lucro"],
                "MargemPct": d["margem_pct"],
                "TicketMedio": d["ticket_medio"],
                "CurvaABC": d["abc"],
            }
        )

    df = pd.DataFrame(registros)
    buf = io.BytesIO()
    df.to_excel(buf, index=False, sheet_name="RelatorioLucro")
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name="relatorio_lucro_metrify.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
