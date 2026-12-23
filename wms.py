#!/usr/bin/env python3
"""NexLog Estoque (WMS) - módulo do NexLog Hub. Não roda sozinho: execute  python nexlog.py"""
import copy, csv, io, json, os, math, re, secrets, sqlite3, struct, zlib
from datetime import date, timedelta
from urllib.parse import urlparse, parse_qs, unquote, quote
from tema import CSS, JS_COMUM, HEAD_TEMA
import seguranca, planilha, apelidos

ANEXOS = ""  # definido pelo hub (pasta das notas fiscais)
SETORES_INICIAIS = ["Expedição", "Manutenção", "Produção", "Administrativo"]
EXT_OK = (".pdf", ".xml", ".png", ".jpg", ".jpeg")


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS wms_itens(id INTEGER PRIMARY KEY, codigo TEXT UNIQUE, nome TEXT, unidade TEXT DEFAULT 'un',
      minimo REAL DEFAULT 0, localizacao TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS wms_setores(id INTEGER PRIMARY KEY, nome TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS wms_mov(id INTEGER PRIMARY KEY, item_id INTEGER, tipo TEXT, data TEXT, qtd REAL,
      valor_unit REAL DEFAULT 0, validade TEXT DEFAULT '', setor TEXT DEFAULT '', motivo TEXT DEFAULT '', nf TEXT DEFAULT '',
      fornecedor TEXT DEFAULT '', usuario TEXT, criado_em TEXT);
    CREATE INDEX IF NOT EXISTS ix_wms_mov_item ON wms_mov(item_id, data);
    CREATE TABLE IF NOT EXISTS wms_config(chave TEXT PRIMARY KEY, valor TEXT);
    CREATE TABLE IF NOT EXISTS wms_notas(id INTEGER PRIMARY KEY, mov_id INTEGER, nome TEXT, arquivo TEXT, enviado_por TEXT, enviado_em TEXT);""")
    for tb, col, ddl in (("wms_itens", "categoria", "TEXT DEFAULT ''"), ("wms_itens", "validade_dias", "INTEGER DEFAULT 0"), ("wms_itens", "grupo", "TEXT DEFAULT ''"), ("wms_mov", "inv", "INTEGER DEFAULT 0"), ("wms_mov", "responsavel", "TEXT DEFAULT ''"), ("wms_mov", "transportadora", "TEXT DEFAULT ''"), ("wms_notas", "tipo", "TEXT DEFAULT 'nf'")):
        if col not in [r[1] for r in c.execute(f"PRAGMA table_info({tb})")]: c.execute(f"ALTER TABLE {tb} ADD COLUMN {col} {ddl}")
    if not c.execute("SELECT 1 FROM wms_setores").fetchone():
        c.executemany("INSERT INTO wms_setores(nome) VALUES(?)", [(s,) for s in SETORES_INICIAIS])
    os.makedirs(ANEXOS, exist_ok=True)
    planilha.init(c)
    apelidos.init(c)
    apelidos.semear(c)
    c.commit()


# ---------- utilitários ----------
def num(x, nome="Valor"):
    try: v = float(str(x).replace(",", ".")) if x not in (None, "") else 0.0
    except ValueError: raise ValueError(f"{nome} inválido")
    if not math.isfinite(v): raise ValueError(f"{nome} inválido")  # recusa "nan" e "inf"
    return v

def dt(s, nome="Data"):
    try: return date.fromisoformat(str(s)).isoformat()
    except ValueError: raise ValueError(f"{nome} inválida")

def br(s): return "/".join(str(s).split("-")[::-1]) if s else ""
def fq(q): return f"{round(float(q), 3):.3f}".rstrip("0").rstrip(".").replace(".", ",")
def rs(v): return "R$ " + f"{v:,.2f}".replace(",", "#").replace(".", ",").replace("#", ".")
def vc(x): return str(round(float(x), 4)).replace(".", ",")


# ---------- consultas ----------
def itens(c, iid=None):
    sql = """SELECT i.id,i.codigo,i.nome,i.unidade,i.minimo,i.localizacao,i.categoria,i.grupo,i.validade_dias,
      COALESCE(SUM(CASE WHEN m.tipo='entrada' THEN m.qtd ELSE -m.qtd END),0) AS saldo,
      COALESCE(SUM(CASE WHEN m.tipo='entrada' THEN m.qtd*m.valor_unit END),0) AS tot_valor,
      COALESCE(SUM(CASE WHEN m.tipo='entrada' THEN m.qtd END),0) AS tot_qtd
      FROM wms_itens i LEFT JOIN wms_mov m ON m.item_id=i.id """ + ("WHERE i.id=? " if iid else "") + "GROUP BY i.id ORDER BY i.nome"
    out = []
    for r in c.execute(sql, (iid,) if iid else ()):
        d = dict(r); tq = d.pop("tot_qtd"); tv = d.pop("tot_valor")
        d["saldo"] = round(d["saldo"], 4)
        d["custo"] = round(tv / tq, 4) if tq else 0.0
        d["valor_estoque"] = round(d["saldo"] * d["custo"], 2)
        d["abaixo"] = d["minimo"] > 0 and d["saldo"] < d["minimo"]
        out.append(d)
    return out


def lotes(c, iid):
    """Lotes (entradas) com saldo restante, assumindo que a saída consome primeiro o que vence antes (FEFO)."""
    ent = c.execute("SELECT id,data,qtd,validade FROM wms_mov WHERE item_id=? AND tipo='entrada' "
                    "ORDER BY (validade=''), validade, data, id", (iid,)).fetchall()
    sai = c.execute("SELECT COALESCE(SUM(qtd),0) FROM wms_mov WHERE item_id=? AND tipo='saida'", (iid,)).fetchone()[0]
    out = []
    for e in ent:
        usado = min(e["qtd"], sai); sai -= usado
        rest = round(e["qtd"] - usado, 4)
        if rest > 0: out.append({"mov_id": e["id"], "validade": e["validade"], "qtd": rest})
    return out


def buscar_mov(c, q, limite=None):
    w, a = [], []
    if q.get("item"): w.append("m.item_id=?"); a.append(int(q["item"]))
    if q.get("tipo") in ("entrada", "saida"): w.append("m.tipo=?"); a.append(q["tipo"])
    if q.get("setor"): w.append("m.setor=?"); a.append(q["setor"])
    if q.get("de"): w.append("m.data>=?"); a.append(q["de"])
    if q.get("ate"): w.append("m.data<=?"); a.append(q["ate"])
    sql = ("SELECT m.*,i.codigo,i.nome AS item,i.unidade FROM wms_mov m JOIN wms_itens i ON i.id=m.item_id"
           + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY m.data DESC,m.id DESC" + (f" LIMIT {int(limite)}" if limite else ""))
    return [dict(r) for r in c.execute(sql, a)]


def dashboard(c, de, ate):
    """Painel só com quantidades (sem valores em R$). Ajustes de inventário não contam como consumo."""
    its = itens(c)
    por_setor = [dict(r) for r in c.execute(
        "SELECT setor, COUNT(*) AS n, COUNT(DISTINCT item_id) AS itens FROM wms_mov WHERE tipo='saida' AND inv=0 AND data BETWEEN ? AND ? "
        "GROUP BY setor ORDER BY n DESC, setor", (de, ate))]
    por_item = [dict(r) for r in c.execute(
        "SELECT i.nome, i.unidade, SUM(m.qtd) AS qtd, COUNT(*) AS n FROM wms_mov m JOIN wms_itens i ON i.id=m.item_id "
        "WHERE m.tipo='saida' AND m.inv=0 AND m.data BETWEEN ? AND ? GROUP BY i.id ORDER BY n DESC, qtd DESC LIMIT 10", (de, ate))]
    ini = (date.today().replace(day=1) - timedelta(days=150)).replace(day=1).isoformat()
    mensal = [dict(r) for r in c.execute(
        "SELECT substr(data,1,7) AS mes, SUM(tipo='entrada') AS entradas, SUM(tipo='saida') AS saidas FROM wms_mov WHERE inv=0 AND data>=? GROUP BY mes ORDER BY mes", (ini,))]
    n_saidas = c.execute("SELECT COUNT(*) FROM wms_mov WHERE tipo='saida' AND inv=0 AND data BETWEEN ? AND ?", (de, ate)).fetchone()[0]
    n_entradas = c.execute("SELECT COUNT(*) FROM wms_mov WHERE tipo='entrada' AND inv=0 AND data BETWEEN ? AND ?", (de, ate)).fetchone()[0]
    val = validade(c, 30)
    return {"n_itens": len(its), "n_abaixo": sum(1 for i in its if i["abaixo"]), "n_saidas": n_saidas, "n_entradas": n_entradas,
            "por_setor": por_setor, "por_item": por_item, "mensal": mensal,
            "n_vencidos": sum(1 for x in val if x["dias"] < 0), "n_vencendo": sum(1 for x in val if x["dias"] >= 0), "validade": val[:20]}


def validade(c, dias=30):
    """Lotes com saldo cuja validade já passou ou vence nos próximos `dias` dias."""
    hj = date.today(); lim = (hj + timedelta(days=dias)).isoformat(); out = []
    for it in itens(c):
        if it["saldo"] <= 0: continue
        for lo in lotes(c, it["id"]):
            if lo["validade"] and lo["validade"] <= lim:
                out.append({"item_id": it["id"], "codigo": it["codigo"], "nome": it["nome"], "unidade": it["unidade"], "validade": lo["validade"],
                            "qtd": lo["qtd"], "dias": (date.fromisoformat(lo["validade"]) - hj).days})
    return sorted(out, key=lambda x: x["validade"])


def avisos(c):
    """Avisos mostrados no Hub para quem tem acesso ao Estoque (só aparecem quando há algo a fazer)."""
    out = []; its = itens(c); ab = sum(1 for i in its if i["abaixo"]); val = validade(c, 30)
    venc = sum(1 for x in val if x["dias"] < 0); prox = len(val) - venc
    if ab: out.append({"texto": f"{ab} item(ns) abaixo do estoque mínimo", "nivel": "alerta"})
    if venc: out.append({"texto": f"{venc} lote(s) com validade vencida", "nivel": "alerta"})
    if prox: out.append({"texto": f"{prox} lote(s) vencem em até 30 dias", "nivel": "info"})
    return out


def resumo_item(c, iid):
    """Dados do item para o popup: saldo, consumo, última compra, lotes e últimas movimentações."""
    its = itens(c, iid)
    if not its: raise ValueError("Item não encontrado")
    it = its[0]; hj = date.today(); iso = lambda n: (hj - timedelta(days=n)).isoformat()
    soma = lambda cond, a=(): c.execute(f"SELECT COALESCE(SUM(qtd),0) FROM wms_mov WHERE item_id=? AND {cond}", (iid,) + tuple(a)).fetchone()[0]
    taxa = taxa_mensal(c, iid, hj)
    ul = c.execute("SELECT data,qtd,valor_unit,fornecedor FROM wms_mov WHERE item_id=? AND tipo='entrada' AND inv=0 ORDER BY data DESC,id DESC LIMIT 1", (iid,)).fetchone()
    return {"item": it, "consumo_30": soma("tipo='saida' AND inv=0 AND data>?", (iso(30),)), "consumo_90": soma("tipo='saida' AND inv=0 AND data>?", (iso(90),)),
            "total_entradas": soma("tipo='entrada' AND inv=0"), "total_saidas": soma("tipo='saida' AND inv=0"), "taxa": round(taxa, 2),
            "cobertura_dias": round(it["saldo"] / taxa * 30) if taxa > 0 and it["saldo"] > 0 else None,
            "ultima": dict(ul) if ul else None, "lotes": lotes(c, iid), "movs": buscar_mov(c, {"item": iid}, 12)}


def inventario(c, d, u):
    """Contagem física: lança a diferença como ajuste (entrada ou saída marcada como inventário; não conta como consumo)."""
    its = itens(c, int(d.get("item_id") or 0))
    if not its: raise ValueError("Selecione um item cadastrado")
    it = its[0]; contado = num(d.get("contado"), "Quantidade contada")
    if d.get("contado") in (None, ""): raise ValueError("Informe a quantidade contada")
    if contado < 0: raise ValueError("A quantidade contada não pode ser negativa")
    dif = round(contado - it["saldo"], 4)
    if abs(dif) < 0.0001: return {"dif": 0, "saldo": it["saldo"], "item": it}
    tipo = "entrada" if dif > 0 else "saida"
    mot = f"Inventário: contagem física {fq(contado)} (sistema {fq(it['saldo'])})" + (" — " + (d.get("obs") or "").strip()[:200] if (d.get("obs") or "").strip() else "")
    c.execute("INSERT INTO wms_mov(item_id,tipo,data,qtd,valor_unit,validade,setor,motivo,nf,fornecedor,usuario,criado_em,inv) VALUES(?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'),1)",
              (it["id"], tipo, date.today().isoformat(), abs(dif), it["custo"], "", "Inventário" if tipo == "saida" else "", mot, "", "", u["nome"]))
    c.commit(); return {"dif": dif, "saldo": itens(c, it["id"])[0]["saldo"], "item": it, "motivo": mot}


def estimar(taxa, meses, minimo, saldo, ult_qtd, un):
    """Estimativa = consumo mensal x meses de cobertura + o que falta para o mínimo (arredondada para cima)."""
    falta = max(0.0, minimo - saldo); bruto = taxa * meses + falta
    sug = max(math.ceil(round(bruto, 4)), math.ceil(round(falta, 4)))
    if taxa == 0 and ult_qtd:
        sug = max(sug, math.ceil(ult_qtd)); txt = f"Sem consumo registrado: repete a última compra ({fq(ult_qtd)} {un})"
    else:
        txt = f"{fq(taxa)} {un} de consumo mensal × {fq(meses)} mês(es) + {fq(falta)} {un} para chegar ao mínimo = {fq(bruto)} {un}"
        if abs(bruto - sug) > 0.0005: txt += f", arredondado para {fq(sug)}"
    return sug, falta, txt


def taxa_mensal(c, iid, hj):
    """Consumo médio por mês, pelo histórico real do item: janela de 30 a 90 dias (nunca divide por meses que ainda não existem)."""
    prim = c.execute("SELECT MIN(data) FROM wms_mov WHERE item_id=?", (iid,)).fetchone()[0]
    hist = (hj - date.fromisoformat(prim)).days if prim else 0
    janela = max(30, min(90, hist))
    cons = c.execute("SELECT COALESCE(SUM(qtd),0) FROM wms_mov WHERE item_id=? AND tipo='saida' AND inv=0 AND data>?",
                     (iid, (hj - timedelta(days=janela)).isoformat())).fetchone()[0]
    return cons / (janela / 30)


def reposicao(c, meses):
    hj = date.today(); res = []
    for it in itens(c):
        if not it["abaixo"]: continue
        ul = c.execute("SELECT * FROM wms_mov WHERE item_id=? AND tipo='entrada' AND inv=0 ORDER BY data DESC,id DESC LIMIT 1", (it["id"],)).fetchone()
        taxa = taxa_mensal(c, it["id"], hj); cons = dias = None
        if ul:
            cons = c.execute("SELECT COALESCE(SUM(qtd),0) FROM wms_mov WHERE item_id=? AND tipo='saida' AND inv=0 AND (data>? OR (data=? AND id>?))",
                             (it["id"], ul["data"], ul["data"], ul["id"])).fetchone()[0]
            dias = (hj - date.fromisoformat(ul["data"])).days
        sug, falta, txt = estimar(taxa, meses, it["minimo"], it["saldo"], ul["qtd"] if ul else 0, it["unidade"])
        pu = ul["valor_unit"] if ul else it["custo"]
        it.update(ultima={"data": ul["data"], "qtd": ul["qtd"], "valor_unit": ul["valor_unit"], "fornecedor": ul["fornecedor"]} if ul else None,
                  consumido=cons, dias=dias, taxa=round(taxa, 2), duracao=round(ul["qtd"] / taxa, 1) if ul and taxa > 0 else None,
                  falta=round(falta, 3), sugestao=sug, valor_est=round(sug * pu, 2), calculo=txt)
        res.append(it)
    return res


def demo_lista(meses):
    """Dados fictícios para pré-visualizar o modelo do PDF."""
    hj = date.today(); out = []
    for cod, nome, un, saldo, mn, loc, q, vu, forn, cons, dias in (("NX-000001", "Filme stretch 500 mm", "rolo", 12, 30, "A-01", 60, 42.9, "Fornecedor Exemplo", 48, 21),
                                                                   ("NX-000002", "Caixa de papelão 40x30", "un", 80, 100, "B-04", 500, 2.5, "Embalagens Exemplo", 420, 30)):
        taxa = cons / (dias / 30); sug, falta, txt = estimar(taxa, meses, mn, saldo, q, un)
        out.append({"codigo": cod, "nome": nome, "unidade": un, "saldo": saldo, "minimo": mn, "localizacao": loc,
                    "ultima": {"data": (hj - timedelta(days=dias)).isoformat(), "qtd": q, "valor_unit": vu, "fornecedor": forn},
                    "consumido": cons, "dias": dias, "taxa": round(taxa, 2), "duracao": round(q / taxa, 1), "falta": falta,
                    "sugestao": sug, "valor_est": round(sug * vu, 2), "calculo": txt})
    return out


def resumo_setor(c, setor, ano, mes, fechados=None):
    """Consumo (saídas, sem ajustes de inventário) por item e por mês de um ano; setor vazio = todos. mes=0 -> ano inteiro."""
    hj = date.today()
    if fechados is None: fechados = hj.month - 1 if ano == hj.year else 12
    fechados = max(1, min(12, fechados))
    w, a = "m.tipo='saida' AND m.inv=0 AND substr(m.data,1,4)=?", [f"{ano:04d}"]
    if setor: w += " AND m.setor=?"; a.append(setor)
    its, por_mes = {}, [0] * 12
    for r in c.execute("SELECT i.id,i.codigo,i.nome,i.unidade,CAST(substr(m.data,6,2) AS INTEGER) AS mes,SUM(m.qtd) AS qtd,COUNT(*) AS n "
                       "FROM wms_mov m JOIN wms_itens i ON i.id=m.item_id WHERE " + w + " GROUP BY i.id,mes", a):
        x = its.setdefault(r["id"], {"id": r["id"], "codigo": r["codigo"], "nome": r["nome"], "unidade": r["unidade"], "meses": [0.0] * 12, "ns": [0] * 12})
        x["meses"][r["mes"] - 1] = round(r["qtd"], 4); x["ns"][r["mes"] - 1] = r["n"]; por_mes[r["mes"] - 1] += r["n"]
    for x in its.values():
        x["total"] = round(sum(x["meses"]), 4); x["media"] = round(sum(x["meses"][:fechados]) / fechados, 2)
        x["qtd_periodo"] = x["meses"][mes - 1] if mes else x["total"]; x["n_periodo"] = x["ns"][mes - 1] if mes else sum(x["ns"])
    lista = sorted((x for x in its.values() if x["qtd_periodo"] > 0), key=lambda x: (-x["qtd_periodo"], x["nome"]))
    wp = "m.tipo='saida' AND m.inv=0 AND substr(m.data,1,4)=?" + (" AND CAST(substr(m.data,6,2) AS INTEGER)=?" if mes else "")
    por_setor = [dict(r) for r in c.execute("SELECT m.setor AS setor,COUNT(*) AS n,COUNT(DISTINCT m.item_id) AS itens FROM wms_mov m WHERE " + wp +
                                            " GROUP BY m.setor ORDER BY n DESC,m.setor", [f"{ano:04d}"] + ([mes] if mes else []))]
    anos = [int(r[0]) for r in c.execute("SELECT DISTINCT substr(data,1,4) FROM wms_mov WHERE tipo='saida' AND inv=0 ORDER BY 1 DESC") if str(r[0]).isdigit()]
    return {"itens": lista, "por_mes": por_mes, "por_setor": por_setor, "anos": anos, "fechados": fechados, "ano": ano, "mes": mes, "setor": setor}


# ---------- escrita ----------
def proximo_codigo(c):
    """Código automático sequencial (NX-000001, NX-000002...) para itens sem código próprio."""
    n = 0
    for (cod,) in c.execute("SELECT codigo FROM wms_itens WHERE codigo LIKE 'NX-%'"):
        if cod[3:].isdigit(): n = max(n, int(cod[3:]))
    return f"NX-{n + 1:06d}"


def salvar_item(c, d, i):
    cod, nome = (d.get("codigo") or "").strip(), (d.get("nome") or "").strip()
    if not nome: raise ValueError("O nome do item é obrigatório")
    if not cod and i is not None: raise ValueError("Informe o código do item")
    auto = not cod or bool(re.fullmatch(r"NX-\d{6}", cod))  # sem código próprio: pode gerar outro se houver conflito
    un = (d.get("unidade") or "un").strip() or "un"; mn = num(d.get("minimo"), "Mínimo"); loc = (d.get("localizacao") or "").strip()
    if mn < 0: raise ValueError("Mínimo não pode ser negativo")
    cat = "consumivel" if d.get("categoria") == "consumivel" else ""; vd = 0
    gr = (d.get("grupo") or "").strip()[:80]
    if cat:  # só itens consumíveis têm prazo de validade
        vd = int(num(d.get("validade_dias"), "Validade (dias)"))
        if vd <= 0: raise ValueError("Informe o prazo de validade, em dias, para itens consumíveis")
        if vd > 36500: raise ValueError("Prazo de validade inválido")
    for tentativa in range(3):
        if not cod: cod = proximo_codigo(c)
        try:
            if i is None: i = c.execute("INSERT INTO wms_itens(codigo,nome,unidade,minimo,localizacao,categoria,validade_dias,grupo) VALUES(?,?,?,?,?,?,?,?)", (cod, nome, un, mn, loc, cat, vd, gr)).lastrowid
            else: c.execute("UPDATE wms_itens SET codigo=?,nome=?,unidade=?,minimo=?,localizacao=?,categoria=?,validade_dias=?,grupo=? WHERE id=?", (cod, nome, un, mn, loc, cat, vd, gr, i))
            break
        except sqlite3.IntegrityError:
            if auto and i is None and tentativa < 2: cod = ""; continue
            raise ValueError("Já existe um item com esse código")
    c.commit(); return i


def lancar(c, d, u):
    its = itens(c, int(d.get("item_id") or 0))
    if not its: raise ValueError("Selecione um item cadastrado")
    it = its[0]; tipo = d.get("tipo")
    if tipo not in ("entrada", "saida"): raise ValueError("Tipo inválido")
    data = dt(d.get("data") or date.today().isoformat()); qtd = num(d.get("qtd"), "Quantidade")
    if qtd <= 0: raise ValueError("A quantidade deve ser maior que zero")
    vu, val, setor = 0.0, "", ""
    if tipo == "entrada":
        vu = num(d.get("valor_unit"), "Valor unitário")
        if vu < 0: raise ValueError("Valor unitário não pode ser negativo")
        val = (d.get("validade") or "").strip()
        if val: val = dt(val, "Validade")
        elif it["categoria"] == "consumivel" and it["validade_dias"]: val = (date.fromisoformat(data) + timedelta(days=it["validade_dias"])).isoformat()
    else:
        if round(qtd, 4) > it["saldo"]: raise ValueError(f"Saldo insuficiente: há {fq(it['saldo'])} {it['unidade']} em estoque")
        setor = (d.get("setor") or "").strip()
        if not c.execute("SELECT 1 FROM wms_setores WHERE nome=?", (setor,)).fetchone(): raise ValueError("Selecione o setor de destino")
        vu = it["custo"]  # saída valorizada pelo custo médio das compras
    mid = c.execute("INSERT INTO wms_mov(item_id,tipo,data,qtd,valor_unit,validade,setor,motivo,nf,fornecedor,usuario,criado_em) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))",
                    (it["id"], tipo, data, qtd, vu, val, setor, (d.get("motivo") or "").strip(), (d.get("nf") or "").strip(),
                     (d.get("fornecedor") or "").strip(), u["nome"])).lastrowid
    resp = (d.get("responsavel") or "").strip()[:80]; tr = (d.get("transportadora") or "").strip()[:80] if tipo == "saida" else ""
    if resp or tr: c.execute("UPDATE wms_mov SET responsavel=?,transportadora=? WHERE id=?", (resp, tr, mid))
    c.commit(); return mid, itens(c, it["id"])[0]["saldo"]


def apagar_mov(c, mid):
    m = c.execute("SELECT * FROM wms_mov WHERE id=?", (mid,)).fetchone()
    if not m: raise ValueError("Movimentação não encontrada")
    if m["tipo"] == "entrada" and itens(c, m["item_id"])[0]["saldo"] - m["qtd"] < -0.0001:
        raise ValueError("Não é possível excluir: já existem saídas que dependem desta entrada")
    for n in c.execute("SELECT arquivo FROM wms_notas WHERE mov_id=?", (mid,)).fetchall():
        try: os.remove(os.path.join(ANEXOS, n[0]))
        except OSError: pass
    c.execute("DELETE FROM wms_notas WHERE mov_id=?", (mid,)); c.execute("DELETE FROM wms_mov WHERE id=?", (mid,)); c.commit()


# ---------- modelos (configuração do PDF e dos CSV, editável pelo administrador) ----------
PDF_PADRAO = {"empresa": "", "titulo": "Reposição de itens", "subtitulo": "", "rodape": "", "cor": "#e9e9e9", "logo": "",
              "nota_formula": True, "assinaturas": False,
              "campos": {"atual_minimo": True, "localizacao": False, "ultima_compra": True, "consumido": True, "consumo_mensal": True,
                         "calculo": True, "sugestao": True, "valor": True}}
# (id, título padrão, tipo: t=texto n=número m=valor em R$ d=data, função)
CSV_MOV = [("data", "Data", "d", lambda r: r["data"]), ("tipo", "Tipo", "t", lambda r: "Entrada" if r["tipo"] == "entrada" else "Saída"),
           ("codigo", "Código", "t", lambda r: r["codigo"]), ("item", "Item", "t", lambda r: r["item"]), ("unidade", "Unidade", "t", lambda r: r["unidade"]),
           ("qtd", "Quantidade", "n", lambda r: r["qtd"]), ("valor_unit", "Valor unitário", "m", lambda r: r["valor_unit"]),
           ("valor_total", "Valor total", "m", lambda r: r["qtd"] * r["valor_unit"]), ("validade", "Validade", "d", lambda r: r["validade"]),
           ("setor", "Setor", "t", lambda r: r["setor"]), ("motivo", "Motivo", "t", lambda r: r["motivo"]), ("nf", "Nota fiscal", "t", lambda r: r["nf"]),
           ("fornecedor", "Fornecedor", "t", lambda r: r["fornecedor"]), ("usuario", "Usuário", "t", lambda r: r["usuario"]),
           ("responsavel", "Responsável", "t", lambda r: r.get("responsavel") or ""), ("transportadora", "Transportadora", "t", lambda r: r.get("transportadora") or "")]
CSV_ITENS = [("codigo", "Código", "t", lambda i: i["codigo"]), ("nome", "Item", "t", lambda i: i["nome"]), ("unidade", "Unidade", "t", lambda i: i["unidade"]),
             ("localizacao", "Localização", "t", lambda i: i["localizacao"]), ("saldo", "Saldo", "n", lambda i: i["saldo"]),
             ("minimo", "Mínimo", "n", lambda i: i["minimo"]), ("custo", "Custo médio", "m", lambda i: i["custo"]),
             ("valor_estoque", "Valor em estoque", "m", lambda i: i["valor_estoque"]),
             ("situacao", "Situação", "t", lambda i: "Abaixo do mínimo" if i["abaixo"] else "OK")]
CATALOGOS = {"csv_mov": CSV_MOV, "csv_itens": CSV_ITENS}


def cfg_padrao(chave):
    if chave == "pdf": return copy.deepcopy(PDF_PADRAO)
    return {"sep": ";", "decimal": ",", "data": "br", "bom": True, "cols": [{"id": k[0], "titulo": k[1], "ativo": True} for k in CATALOGOS[chave]]}


def cfg_limpar(chave, d, base):
    """Valida/normaliza uma configuração (vinda do banco ou da tela), partindo dos valores padrão/atuais em 'base'."""
    d = d if isinstance(d, dict) else {}; cfg = copy.deepcopy(base); txt = lambda v, n: str(v or "").strip()[:n]
    if chave == "pdf":
        for k, n in (("empresa", 80), ("titulo", 80), ("subtitulo", 160), ("rodape", 200)):
            if k in d: cfg[k] = txt(d[k], n)
        if not cfg["titulo"]: cfg["titulo"] = PDF_PADRAO["titulo"]
        if re.fullmatch(r"#[0-9a-fA-F]{6}", str(d.get("cor", ""))): cfg["cor"] = d["cor"]
        for k in ("nota_formula", "assinaturas"):
            if k in d: cfg[k] = bool(d[k])
        for k in cfg["campos"]:
            if isinstance(d.get("campos"), dict) and k in d["campos"]: cfg["campos"][k] = bool(d["campos"][k])
        if "logo" in d and re.fullmatch(r"modelo_logo_[0-9a-f]+\.(png|jpg|jpeg)", str(d["logo"])): cfg["logo"] = d["logo"]
        return cfg
    if d.get("sep") in (";", ",", "\t"): cfg["sep"] = d["sep"]
    if d.get("decimal") in (",", "."): cfg["decimal"] = d["decimal"]
    if d.get("data") in ("br", "iso"): cfg["data"] = d["data"]
    if "bom" in d: cfg["bom"] = bool(d["bom"])
    if cfg["sep"] == cfg["decimal"]: cfg["decimal"] = "." if cfg["sep"] == "," else ","
    if isinstance(d.get("cols"), list):
        nomes = {k[0]: k[1] for k in CATALOGOS[chave]}; ordem, vistos = [], set()
        for col in d["cols"]:
            if isinstance(col, dict) and col.get("id") in nomes and col["id"] not in vistos:
                ordem.append({"id": col["id"], "titulo": txt(col.get("titulo"), 60) or nomes[col["id"]], "ativo": bool(col.get("ativo"))}); vistos.add(col["id"])
        ordem += [{"id": k, "titulo": t, "ativo": False} for k, t in nomes.items() if k not in vistos]
        cfg["cols"] = ordem
    return cfg


def cfg_get(c, chave):
    base = cfg_padrao(chave); r = c.execute("SELECT valor FROM wms_config WHERE chave=?", (chave,)).fetchone()
    if not r: return base
    try: return cfg_limpar(chave, json.loads(r[0]), base)
    except ValueError: return base


def cfg_set(c, chave, cfg):
    c.execute("INSERT INTO wms_config(chave,valor) VALUES(?,?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor", (chave, json.dumps(cfg, ensure_ascii=False)))
    c.commit()


def csv_gerar(h, c, chave, nome, linhas):
    cfg = cfg_get(c, chave); cat = {k[0]: k for k in CATALOGOS[chave]}; cols = [x for x in cfg["cols"] if x["ativo"]] or cfg_padrao(chave)["cols"]
    def fmt(tipo, v):
        if tipo == "n": return f"{round(float(v), 4):.4f}".rstrip("0").rstrip(".").replace(".", cfg["decimal"])
        if tipo == "m": return f"{float(v):.2f}".replace(".", cfg["decimal"])
        if tipo == "d": return br(v) if cfg["data"] == "br" else (v or "")
        return v
    o = io.StringIO(); w = csv.writer(o, delimiter=cfg["sep"]); w.writerow([x["titulo"] for x in cols])
    for r in linhas: w.writerow([fmt(cat[x["id"]][2], cat[x["id"]][3](r)) for x in cols])
    return h.send((("\ufeff" if cfg["bom"] else "") + o.getvalue()).encode(), ctype="text/csv", extra={"Content-Disposition": f"attachment; filename={nome}"})


# ---------- PDF (escritor mínimo, sem bibliotecas) ----------
def png_unfilter(raw, w, h, bpp):
    stride = w * bpp; out = bytearray(); prev = bytearray(stride); pos = 0
    for _ in range(h):
        ft = raw[pos]; ln = bytearray(raw[pos + 1:pos + 1 + stride]); pos += 1 + stride
        if ft == 1:
            for i in range(bpp, stride): ln[i] = (ln[i] + ln[i - bpp]) & 255
        elif ft == 2:
            for i in range(stride): ln[i] = (ln[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(stride): ln[i] = (ln[i] + (((ln[i - bpp] if i >= bpp else 0) + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = ln[i - bpp] if i >= bpp else 0; b = prev[i]; cc = prev[i - bpp] if i >= bpp else 0
                p = a + b - cc; pa, pb, pc = abs(p - a), abs(p - b), abs(p - cc)
                ln[i] = (ln[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else cc)) & 255
        out += ln; prev = ln
    return out


def img_pdf(d):
    """Lê PNG (RGB, RGBA ou cinza, 8 bits) ou JPG e devolve os dados para embutir no PDF."""
    if d[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(d):
            if d[i] != 0xFF: i += 1; continue
            mk = d[i + 1]
            if mk in (0xC0, 0xC1, 0xC2):
                h, w, n = int.from_bytes(d[i + 5:i + 7], "big"), int.from_bytes(d[i + 7:i + 9], "big"), d[i + 9]
                if n not in (1, 3): raise ValueError("JPG em CMYK não é suportado; use PNG ou JPG comum")
                return {"w": w, "h": h, "cs": "DeviceGray" if n == 1 else "DeviceRGB", "filter": "DCTDecode", "data": d}
            i += 2 if mk == 0xFF or mk == 0xD8 or mk == 0x01 or 0xD0 <= mk <= 0xD7 else 2 + int.from_bytes(d[i + 2:i + 4], "big")
        raise ValueError("JPG inválido")
    if d[:8] != b"\x89PNG\r\n\x1a\n": raise ValueError("Use uma imagem PNG ou JPG")
    pos, idat, w = 8, b"", 0
    while pos + 8 <= len(d):
        ln = int.from_bytes(d[pos:pos + 4], "big"); tp = d[pos + 4:pos + 8]; body = d[pos + 8:pos + 8 + ln]; pos += 12 + ln
        if tp == b"IHDR": w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", body)
        elif tp == b"IDAT": idat += body
        elif tp == b"IEND": break
    if not w or not idat: raise ValueError("PNG inválido")
    if bd != 8 or il != 0 or ct not in (0, 2, 6): raise ValueError("PNG não suportado: salve como PNG RGB/RGBA de 8 bits, sem entrelaçamento (ou use JPG)")
    if w * h > 1_500_000: raise ValueError("Imagem muito grande: reduza para no máximo cerca de 1200 x 1200 pixels")
    if ct in (0, 2):
        n = 1 if ct == 0 else 3
        return {"w": w, "h": h, "cs": "DeviceGray" if n == 1 else "DeviceRGB", "filter": "FlateDecode",
                "parms": f"<< /Predictor 15 /Colors {n} /BitsPerComponent 8 /Columns {w} >>", "data": idat}
    un = png_unfilter(zlib.decompress(idat), w, h, 4); rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = un[0::4], un[1::4], un[2::4]
    return {"w": w, "h": h, "cs": "DeviceRGB", "filter": "FlateDecode", "data": zlib.compress(bytes(rgb)), "smask": zlib.compress(bytes(un[3::4]))}


_IMG = {}
def carregar_logo(arq):
    if arq not in _IMG: _IMG[arq] = img_pdf(open(arq, "rb").read())
    return _IMG[arq]


def make_pdf(pages, img=None):
    """pages: lista de páginas; cada uma = lista de ('t',x,y,tam,negrito,texto[,rgb]) | ('r',x,y,w,h,cinza_ou_rgb) | ('i',x,y,w,h) [logo]."""
    out, offs = [b"%PDF-1.4\n"], []
    def obj(body):
        offs.append(sum(len(x) for x in out)); out.append(f"{len(offs)} 0 obj\n".encode() + body + b"\nendobj\n")
    cor = lambda g: f"{g[0]:.3f} {g[1]:.3f} {g[2]:.3f} rg" if isinstance(g, tuple) else f"{g} g"
    n = len(pages); im = 5 + 2 * n
    obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    obj(("<< /Type /Pages /Count %d /Kids [%s] >>" % (n, " ".join(f"{6 + 2 * i} 0 R" for i in range(n)))).encode())
    obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    xo = f" /XObject << /Im1 {im} 0 R >>" if img else ""
    for ops in pages:
        s = []
        for o in ops:
            if o[0] == "t":
                _, x, y, tam, neg, txt = o[:6]
                t = txt.encode("cp1252", "replace").decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                s.append((cor(o[6]) + " " if len(o) > 6 else "") + f"BT /F{2 if neg else 1} {tam} Tf {x} {y} Td ({t}) Tj ET" + (" 0 g" if len(o) > 6 else ""))
            elif o[0] == "r":
                _, x, y, w, h, g = o; s.append(f"{cor(g)} {x} {y} {w} {h} re f 0 g")
            elif img:
                _, x, y, w, h = o; s.append(f"q {w:.2f} 0 0 {h:.2f} {x} {y} cm /Im1 Do Q")
        data = "\n".join(s).encode("latin-1")
        obj(b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream")
        obj(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >>%s >> /Contents %d 0 R >>" % (xo, len(offs))).encode())
    if img:
        d = f"<< /Type /XObject /Subtype /Image /Width {img['w']} /Height {img['h']} /ColorSpace /{img['cs']} /BitsPerComponent 8 /Filter /{img['filter']}"
        if img.get("parms"): d += f" /DecodeParms {img['parms']}"
        if img.get("smask"): d += f" /SMask {im + 1} 0 R"
        obj((d + " /Length %d >>\nstream\n" % len(img["data"])).encode() + img["data"] + b"\nendstream")
        if img.get("smask"):
            obj((f"<< /Type /XObject /Subtype /Image /Width {img['w']} /Height {img['h']} /ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n" % len(img["smask"])).encode() + img["smask"] + b"\nendstream")
    xr = sum(len(x) for x in out); total = len(offs) + 1
    out.append(b"xref\n0 %d\n0000000000 65535 f \n" % total)
    out += [b"%010d 00000 n \n" % o for o in offs]
    out.append(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (total, xr))
    return b"".join(out)


def pdf_reposicao(lista, meses, cfg, logo=None):
    hj = date.today().strftime("%d/%m/%Y"); campos = cfg["campos"]
    cor = tuple(int(cfg["cor"][k:k + 2], 16) / 255 for k in (1, 3, 5))
    txt = (0.1, 0.1, 0.1) if 0.299 * cor[0] + 0.587 * cor[1] + 0.114 * cor[2] > 0.55 else (1, 1, 1)
    cinza = (0.35, 0.35, 0.35)
    def cab():
        ops, x, ty = [], 40, 802
        if logo:
            hl = 38; wl = min(150, logo["w"] / logo["h"] * hl); ops.append(("i", 40, 774, wl, hl)); x = 40 + wl + 14
        linhas = ([(cfg["empresa"], 15, True, None), (cfg["titulo"], 10.5, True, None)] if cfg["empresa"] else [(cfg["titulo"], 15, True, None)])
        if cfg["subtitulo"]: linhas.append((cfg["subtitulo"], 8.5, False, cinza))
        linhas.append((f"Emitido em {hj}  |  Cobertura considerada: {fq(meses)} mês(es)  |  Itens abaixo do mínimo: {len(lista)}", 8.5, False, cinza))
        for t, tam, neg, cc in linhas:
            ops.append(("t", x, ty, tam, neg, t) + ((cc,) if cc else ())); ty -= tam + 4
        ry = min(ty, 774 if logo else ty) - 2; ops.append(("r", 40, ry, 515, 0.8, 0.6)); return ops, ry - 22
    pags = []; ops, y = cab()
    if not lista: ops.append(("t", 40, y, 11, False, "Nenhum item abaixo do estoque mínimo."))
    for it in lista:
        un = it["unidade"]; ul = it["ultima"]; L = []
        if campos["atual_minimo"]: L.append((f"Quantidade atual: {fq(it['saldo'])} {un}     |     Estoque mínimo: {fq(it['minimo'])} {un}", False))
        if campos["localizacao"] and it.get("localizacao"): L.append((f"Localização: {it['localizacao']}", False))
        if campos["ultima_compra"]:
            L.append((f"Última compra: {br(ul['data'])} - {fq(ul['qtd'])} {un} a {rs(ul['valor_unit'])}" + (f" - {ul['fornecedor']}"[:40] if ul["fornecedor"] else "")
                      if ul else "Última compra: sem compra registrada", False))
        if campos["consumido"]:
            L.append((f"Consumido desde a última compra: {fq(it['consumido'])} {un} " + ("(compra feita hoje)" if it["dias"] == 0 else f"em {it['dias']} dia(s)")
                      if ul else "Consumido desde a última compra: -", False))
        if campos["consumo_mensal"]:
            L.append((f"Consumo médio mensal: {fq(it['taxa'])} {un}" + (f"     |     a última compra durou cerca de {fq(it['duracao'])} mês(es)" if it["duracao"] else ""), False))
        if campos["calculo"]: L.append(("Cálculo: " + it["calculo"], False))
        if campos["sugestao"]: L.append((f"Estimativa de compra: {fq(it['sugestao'])} {un}" + (f"   (aprox. {rs(it['valor_est'])})" if campos["valor"] else ""), True))
        elif campos["valor"]: L.append((f"Valor aproximado da compra: {rs(it['valor_est'])}", True))
        h = 14 * len(L) + 34
        if y - h < 92: pags.append(ops); ops, y = cab()
        ops += [("r", 40, y - 16, 515, 20, cor), ("t", 46, y - 10, 11, True, it["nome"][:60], txt), ("t", 440, y - 10, 9, False, f"Cód. {it['codigo']}"[:28], txt)]
        for k, (t, neg) in enumerate(L): ops.append(("t", 46, y - 32 - 14 * k, 10.5 if neg else 9, neg, t))
        y -= h
    if cfg["assinaturas"]:
        if y - 60 < 92: pags.append(ops); ops, y = cab()
        for x, t in ((46, "Solicitante"), (320, "Aprovador")):
            ops += [("r", x, y - 36, 220, 0.6, (0, 0, 0)), ("t", x, y - 48, 8.5, False, t)]
    pags.append(ops)
    nota = (["Estimativa = consumo médio mensal x meses de cobertura + (mínimo - quantidade atual), arredondada para cima.",
             "Consumo médio mensal = saídas dos últimos 30 a 90 dias (conforme o histórico do item) / meses do período.",
             "Se não houve consumo registrado, a estimativa repete a quantidade da última compra."] if cfg["nota_formula"] else [])
    for i, p in enumerate(pags):
        for k, t in enumerate(nota): p.append(("t", 40, 70 - 9 * k, 7.5, False, t))
        if cfg["rodape"]: p.append(("t", 40, 34, 8.5, True, cfg["rodape"]))
        p.append(("t", 505, 22, 8, False, f"Página {i + 1}/{len(pags)}"))
    return make_pdf(pags, logo)


# ---------- rotas ----------
def handle(h, c, m, sub, u, papel):
    adm = papel == "admin"
    q = {k: v[0] for k, v in parse_qs(urlparse(h.path).query).items()}
    if m == "GET" and sub == "/": return h.send(PAGE.encode(), ctype="text/html")
    if sub.startswith("/api/planilha"): return planilha.handle(h, c, m, sub, u, adm)
    if m == "GET" and sub == "/api/itens":
        return h.send({"itens": itens(c), "setores": [r[0] for r in c.execute("SELECT nome FROM wms_setores ORDER BY nome")],
                       "fornecedores": [r[0] for r in c.execute("SELECT DISTINCT fornecedor FROM wms_mov WHERE fornecedor<>'' ORDER BY fornecedor")],
                       "locais": [r[0] for r in c.execute("SELECT DISTINCT localizacao FROM wms_itens WHERE localizacao<>'' ORDER BY localizacao")]})
    if m == "GET" and sub == "/api/proximo-codigo": return h.send({"codigo": proximo_codigo(c)})
    if sub == "/api/itens" and m == "POST":
        d = h.body(); i = salvar_item(c, d, None); h.log(u, "estoque", f"cadastrou o item «{(d.get('nome') or '').strip()}»", f"código {itens(c, i)[0]['codigo']}")
        return h.send({"ok": 1, "id": i})
    m_ = re.fullmatch(r"/api/item/(\d+)/resumo", sub)
    if m_ and m == "GET": return h.send(resumo_item(c, int(m_.group(1))))
    if sub == "/api/validade" and m == "GET": return h.send({"lotes": validade(c, int(num(q.get("dias") or 30, "Dias")))})
    if sub == "/api/inventario" and m == "POST":
        r = inventario(c, h.body(), u); it = r["item"]
        h.log(u, "estoque", f"fez a contagem de inventário de «{it['nome']}»", f"sistema {fq(it['saldo'])} → contado {fq(it['saldo'] + r['dif'])} ({'sem diferença' if not r['dif'] else ('ajuste de %+g' % round(r['dif'], 4))})")
        return h.send({"ok": 1, "dif": r["dif"], "saldo": r["saldo"], "nome": it["nome"], "unidade": it["unidade"]})
    if sub.startswith("/api/itens/"):
        i = int(sub.split("/")[-1])
        if m == "PUT":
            ant = (itens(c, i) or [None])[0]; salvar_item(c, h.body(), i); novo = itens(c, i)[0]
            if ant:
                nomes = (("codigo", "Código"), ("nome", "Nome"), ("unidade", "Unidade"), ("minimo", "Mínimo"), ("localizacao", "Local"), ("categoria", "Categoria"), ("grupo", "Grupo"), ("validade_dias", "Validade (dias)"))
                dif = [f"{n}: {ant[k]} → {novo[k]}" for k, n in nomes if str(ant[k]) != str(novo[k])]
                if dif: h.log(u, "estoque", f"editou o item «{ant['nome']}»", "; ".join(dif))
            return h.send({"ok": 1})
        if m == "DELETE":
            if not adm: return h.send({"erro": "Somente o administrador exclui itens"}, 403)
            if c.execute("SELECT 1 FROM wms_mov WHERE item_id=?", (i,)).fetchone(): return h.send({"erro": "O item tem movimentações e não pode ser excluído"}, 400)
            ant = (itens(c, i) or [None])[0]
            c.execute("DELETE FROM wms_itens WHERE id=?", (i,)); c.commit()
            if ant: h.log(u, "estoque", f"excluiu o item «{ant['nome']}»", f"código {ant['codigo']}")
            return h.send({"ok": 1})
    if sub in ("/api/setores", ) or sub.startswith("/api/setores/"):
        if not adm: return h.send({"erro": "Somente o administrador gerencia setores"}, 403)
        if m == "POST":
            nome = (h.body().get("nome") or "").strip()
            if not nome: return h.send({"erro": "Informe o nome"}, 400)
            try: c.execute("INSERT INTO wms_setores(nome) VALUES(?)", (nome,))
            except sqlite3.IntegrityError: return h.send({"erro": "Esse setor já existe"}, 400)
            c.commit(); h.log(u, "estoque", f"cadastrou o setor «{nome}»"); return h.send({"ok": 1})
        if m == "DELETE":
            nome = unquote(sub.split("/")[-1])
            if c.execute("SELECT 1 FROM wms_mov WHERE setor=?", (nome,)).fetchone(): return h.send({"erro": "Setor em uso por movimentações; não pode ser excluído"}, 400)
            c.execute("DELETE FROM wms_setores WHERE nome=?", (nome,)); c.commit(); h.log(u, "estoque", f"excluiu o setor «{nome}»"); return h.send({"ok": 1})
    if sub == "/api/mov" and m == "GET":
        rows = buscar_mov(c, q, 1000); nt = {}
        for n in c.execute("SELECT id,mov_id,nome,tipo FROM wms_notas ORDER BY id"): nt.setdefault(n["mov_id"], []).append({"id": n["id"], "nome": n["nome"], "tipo": n["tipo"]})
        for r in rows: r["notas"] = nt.get(r["id"], [])
        return h.send({"mov": rows})
    if sub == "/api/mov" and m == "POST":
        d = h.body(); novo = None
        if d.get("novo_item"):  # primeira entrada de um item: cria o item (gerando o código, se não informado) e lança a entrada
            if d.get("tipo") != "entrada": raise ValueError("Um item novo só pode ser criado em uma entrada")
            novo = salvar_item(c, d["novo_item"], None); d["item_id"] = novo
        try: mid, saldo = lancar(c, d, u)
        except ValueError:
            if novo: c.execute("DELETE FROM wms_itens WHERE id=?", (novo,)); c.commit()
            raise
        it = itens(c, int(d["item_id"]))[0]
        if novo: h.log(u, "estoque", f"cadastrou o item «{it['nome']}» (primeira entrada)", f"código {it['codigo']}")
        h.log(u, "estoque", f"registrou {'entrada' if d.get('tipo') == 'entrada' else 'saída'} de {fq(num(d.get('qtd')))} {it['unidade']} — {it['nome']}",
              (f"fornecedor {(d.get('fornecedor') or '').strip()} · " if d.get('tipo') == 'entrada' and (d.get('fornecedor') or '').strip() else "") + (f"setor {(d.get('setor') or '').strip()} · " if d.get('tipo') == 'saida' else "") + f"saldo depois: {fq(saldo)}")
        return h.send({"ok": 1, "id": mid, "saldo": saldo, "nome": it["nome"], "unidade": it["unidade"], "codigo_novo": it["codigo"] if novo else ""})
    if sub.startswith("/api/mov/") and m == "DELETE":
        if not adm: return h.send({"erro": "Somente o administrador exclui movimentações"}, 403)
        mid = int(sub.split("/")[-1]); mv = c.execute("SELECT m.*,i.nome FROM wms_mov m JOIN wms_itens i ON i.id=m.item_id WHERE m.id=?", (mid,)).fetchone()
        apagar_mov(c, mid)
        if mv: h.log(u, "estoque", f"excluiu {'a entrada' if mv['tipo'] == 'entrada' else 'a saída'} #{mid} de «{mv['nome']}»", f"{mv['data']} · qtd {fq(mv['qtd'])} · lançada por {mv['usuario']}")
        return h.send({"ok": 1})
    if sub.startswith("/api/anexo/"):
        i = int(sub.split("/")[-1])
        if m == "POST":
            mv = c.execute("SELECT tipo,inv FROM wms_mov WHERE id=?", (i,)).fetchone()
            if not mv: return h.send({"erro": "Lançamento não encontrado"}, 404)
            if mv["inv"]: return h.send({"erro": "Ajustes de inventário não têm anexos"}, 400)
            tp = "nf" if mv["tipo"] == "entrada" else "req"  # entrada: nota fiscal | saída: requisição dos itens
            nome = os.path.basename(unquote(q.get("nome", "nota")))[-150:]
            ext = os.path.splitext(nome)[1].lower()
            if ext not in EXT_OK: return h.send({"erro": "Formato não permitido (use PDF, XML, PNG ou JPG)"}, 400)
            dados = seguranca.ler_upload(h)
            if not seguranca.anexo_ok(ext, dados): return h.send({"erro": "O conteúdo do arquivo não corresponde ao formato informado"}, 400)
            arq = f"{i}_{secrets.token_hex(4)}_" + "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in nome)
            with open(os.path.join(ANEXOS, arq), "wb") as fh: fh.write(dados)
            c.execute("INSERT INTO wms_notas(mov_id,nome,arquivo,enviado_por,enviado_em,tipo) VALUES(?,?,?,?,datetime('now','localtime'),?)", (i, nome, arq, u["nome"], tp))
            c.commit(); h.log(u, "estoque", f"anexou {'a nota fiscal' if tp == 'nf' else 'a requisição'} «{nome}» ao lançamento #{i}"); return h.send({"ok": 1})
        r = c.execute("SELECT * FROM wms_notas WHERE id=?", (i,)).fetchone()
        if not r: return h.send({"erro": "Arquivo não encontrado"}, 404)
        if m == "DELETE":
            if not adm: return h.send({"erro": "Somente o administrador remove arquivos"}, 403)
            try: os.remove(os.path.join(ANEXOS, r["arquivo"]))
            except OSError: pass
            c.execute("DELETE FROM wms_notas WHERE id=?", (i,)); c.commit(); h.log(u, "estoque", f"removeu {'a nota fiscal' if r['tipo'] == 'nf' else 'a requisição'} «{r['nome']}»"); return h.send({"ok": 1})
        ct, cab = seguranca.cabecalhos_download(os.path.splitext(r["arquivo"])[1], r["nome"], quote)
        with open(os.path.join(ANEXOS, os.path.basename(r["arquivo"])), "rb") as fh:
            return h.send(fh.read(), ctype=ct, extra=cab)
    if sub == "/api/resumo-setor" and m == "GET":
        hj = date.today(); mes = int(num(q.get("mes") or 0, "Mês"))
        if not 0 <= mes <= 12: raise ValueError("Mês inválido")
        fe = q.get("fechados")
        return h.send(resumo_setor(c, (q.get("setor") or "").strip(), int(num(q.get("ano") or hj.year, "Ano")), mes, int(num(fe, "Meses fechados")) if fe else None))
    if sub == "/api/dashboard":
        hj = date.today(); return h.send(dashboard(c, q.get("de") or hj.replace(day=1).isoformat(), q.get("ate") or hj.isoformat()))
    if sub in ("/api/reposicao", "/api/reposicao.pdf"):
        meses = max(0.0, num(q.get("meses") or 1, "Meses de cobertura")); lista = demo_lista(meses) if q.get("demo") else reposicao(c, meses)
        if sub.endswith(".pdf"):
            cfg = cfg_get(c, "pdf"); logo = None
            if cfg["logo"]:
                try: logo = carregar_logo(os.path.join(ANEXOS, cfg["logo"]))
                except (OSError, ValueError): logo = None
            return h.send(pdf_reposicao(lista, meses, cfg, logo), ctype="application/pdf",
                          extra={"Content-Disposition": f"inline; filename=reposicao_{date.today().isoformat()}.pdf"})
        return h.send({"itens": lista, "meses": meses})
    if sub == "/api/backup":
        if not adm: return h.send({"erro": "Somente o administrador gerencia backups"}, 403)
        pasta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backup")
        if m == "GET":
            arq = []
            if os.path.isdir(pasta):
                for n in os.listdir(pasta):
                    p = os.path.join(pasta, n)
                    if os.path.isfile(p): arq.append({"nome": n, "tamanho": os.path.getsize(p), "quando": os.path.getmtime(p)})
            arq.sort(key=lambda a: -a["quando"])
            import time as _t
            for a in arq: a["quando"] = _t.strftime("%d/%m/%Y %H:%M", _t.localtime(a["quando"]))
            return h.send({"arquivos": arq[:30], "pasta": pasta})
        if m == "POST":
            import time as _t, shutil as _sh
            os.makedirs(pasta, exist_ok=True)
            nome = "nexlog-manual-" + _t.strftime("%Y%m%d-%H%M%S") + ".db"; dest = os.path.join(pasta, nome)
            try:
                c.commit(); d2 = sqlite3.connect(dest); c.backup(d2); d2.close()
            except AttributeError:
                _sh.copy2(c.execute("PRAGMA database_list").fetchone()[2], dest)
            h.log(u, "estoque", "fez um backup manual do banco", nome)
            return h.send({"ok": 1, "arquivo": nome, "tamanho": os.path.getsize(dest)})
    if sub == "/api/modelos/logo":
        if m == "GET":
            f = cfg_get(c, "pdf")["logo"]
            if not f or not os.path.exists(os.path.join(ANEXOS, f)): return h.send({"erro": "Sem logo"}, 404)
            return h.send(open(os.path.join(ANEXOS, f), "rb").read(), ctype="image/png" if f.endswith(".png") else "image/jpeg")
        if not adm: return h.send({"erro": "Somente o administrador personaliza os modelos"}, 403)
        cfg = cfg_get(c, "pdf"); velho = cfg["logo"]
        if m == "POST":
            dados = seguranca.ler_upload(h, 3 * 1024 * 1024)
            img_pdf(dados)  # valida (levanta ValueError com a explicação)
            ext = ".png" if dados[:4] == b"\x89PNG" else ".jpg"; cfg["logo"] = "modelo_logo_" + secrets.token_hex(4) + ext
            with open(os.path.join(ANEXOS, cfg["logo"]), "wb") as fh: fh.write(dados)
        elif m == "DELETE": cfg["logo"] = ""
        else: return h.send({"erro": "Não encontrado"}, 404)
        cfg_set(c, "pdf", cfg)
        if velho and velho != cfg["logo"]:
            try: os.remove(os.path.join(ANEXOS, velho))
            except OSError: pass
        return h.send({"ok": 1, "logo": cfg["logo"]})
    if sub == "/api/modelos":
        if not adm: return h.send({"erro": "Somente o administrador personaliza os modelos"}, 403)
        if m == "GET": return h.send({k: cfg_get(c, k) for k in ("pdf", "csv_mov", "csv_itens")})
        if m == "PUT":
            d = h.body()
            for k in ("pdf", "csv_mov", "csv_itens"):
                if k not in d: continue
                atual = cfg_get(c, k); novo = cfg_limpar(k, d[k], atual)
                if k == "pdf": novo["logo"] = atual["logo"]
                elif not any(x["ativo"] for x in novo["cols"]): raise ValueError("Marque ao menos uma coluna em cada planilha CSV")
                cfg_set(c, k, novo)
            h.log(u, "estoque", "alterou os modelos de PDF/CSV"); return h.send({"ok": 1})
    if sub == "/api/export/mov.csv": return csv_gerar(h, c, "csv_mov", "movimentacoes.csv", list(reversed(buscar_mov(c, q))))
    if sub == "/api/export/itens.csv": return csv_gerar(h, c, "csv_itens", "estoque.csv", itens(c))
    return h.send({"erro": "Não encontrado"}, 404)


# ---------- interface ----------
PAGE = ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>NexLog Estoque</title>' + HEAD_TEMA + '<style>' + CSS + '</style></head><body><div id="app"></div><script>' + JS_COMUM + planilha.JS + r"""const $=s=>document.querySelector(s),API='/estoque/api/';
const E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const N=s=>String(s??'').normalize('NFD').replace(/[̀-ͯ]/g,'').toLowerCase();
const R=v=>(+v||0).toLocaleString('pt-BR',{style:'currency',currency:'BRL'}),Q=v=>(+v||0).toLocaleString('pt-BR',{maximumFractionDigits:3}),D=s=>s?s.split('-').reverse().join('/'):'';
let ME,ITENS=[],SETORES=[],TIPO='entrada',EDIT=null,ADM=false,MOVS=[],FORN=[],LOCAIS=[],UNIDS=[],GRUPOS=[];
let PF={de:'',ate:''},EF={so:false,cat:'',loc:'',q:''},HF={item:'',tipo:'',setor:'',de:'',ate:'',q:''},VF={q:'',loc:''};
let LOTE=(()=>{try{return localStorage.getItem('nx-lote')!='0'}catch(e){return true}})(),LCTX=false,SESS=[];
const UNID=['un','cx','pç','kg','g','L','ml','m','rolo','pct','par','kit','saco','fardo'];
async function api(p,m='GET',b){const r=await fetch(API+p,{method:m,headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
 if(r.status==401){location='/';throw new Error('Sessão expirada')}const j=await r.json();if(!r.ok)throw new Error(j.erro||'Erro');return j}
const hero=(t,s,ks='')=>`<div class="hero"><div><h1>${t}</h1><p>${s}</p></div>${ks}</div>`;
const kp=(t,v,cor='',id='')=>`<div class="k">${t}<br><b${id?` id="${id}"`:''}${cor?` style="color:${cor}"`:''}>${v}</b></div>`;
const fpanel=(inner,acoes='')=>`<div class="fwrap"><button class="btn o" onclick="filtrosAbrir(this)">Filtros<span class="badge" id="fcnt"></span></button><div class="fpanel hide">${inner}<div class="acoes">${acoes}<button class="btn s" onclick="filtrosFechar()">Fechar</button></div></div></div>`;
const setCnt=n=>{const b=$('#fcnt');if(b)b.textContent=n||''};
const NAV=[['painel','Painel','painel'],['consumo','Consumo','painel'],['estoque','Estoque','estoque'],['mov','Movimentar','mov'],['hist','Histórico','hist'],['inv','Inventário','inv'],['repo','Reposição','repo'],['etq','Etiquetas','etq'],['cad','Cadastros','cad']];
async function boot(){const r=await fetch('/api/me');if(!r.ok){location='/';return}ME=await r.json();ADM=(ME.apps.find(a=>a.id=='estoque')||{}).papel=='admin';
 $('#app').innerHTML=`<div class="top"><span>NexLog — Controle de estoque</span>${TEMA_BTN}</div><div class="nav"><button class="hb" onclick="menuAbrir()" aria-label="Abrir menu"><i></i><i></i><i></i></button><a href="/" class="logoa" title="Voltar ao Hub" aria-label="Voltar ao Hub"><img src="/logo.png" class="logo" alt="" onerror="this.style.display='none'"></a><span class="sp"></span><span>${E(ME.nome)}</span><button class="btn" onclick="sair()">Sair</button></div>
${drawer([{s:'Navegação'},{href:'/',t:'Hub',ic:'hub'}].concat(NAV.map(([k,t,ic])=>({id:k,t,ic}))).concat(ADM?[{s:'Administração'},{id:'modelos',t:'Modelos de PDF/CSV',ic:'modelos'},{id:'planilha',t:'Planilha',ic:'csv'},{id:'backup',t:'Backup',ic:'modelos'},{href:'/#historico-estoque',t:'Histórico de edições',ic:'hist'}]:[]),ME.nome)}<main id="m"></main>`;go('painel');avisoBackup()}
async function sair(){await fetch('/api/logout',{method:'POST'});location='/'}
async function carregar(){const j=await api('itens');ITENS=j.itens;SETORES=j.setores;FORN=j.fornecedores;LOCAIS=j.locais;UNIDS=[...new Set([...UNID,...ITENS.map(i=>i.unidade)])];GRUPOS=[...new Set(ITENS.map(i=>i.grupo).filter(Boolean))].sort((a,b)=>a.localeCompare(b,"pt"))}
function selNovo(id,lista,val,ph){const l=[...new Set([...lista,...(val&&!lista.includes(val)?[val]:[])])];return `<select id="${id}" onchange="novoSel('${id}')"><option value="">${ph}</option>${l.map(x=>`<option ${x==val?'selected':''}>${E(x)}</option>`).join('')}<option value="__novo">+ Novo...</option></select><input id="${id}-n" class="hide" placeholder="Digite o novo valor" style="margin-top:6px">`}
function novoSel(id){const n=$('#'+id).value=='__novo';$('#'+id+'-n').classList.toggle('hide',!n);if(n)$('#'+id+'-n').focus()}
const vSel=id=>$('#'+id).value=='__novo'?$('#'+id+'-n').value.trim():$('#'+id).value;
function go(v){$('#m').onkeydown=null;menuFechar();filtrosFechar();marcaMenu(v);if(v!='etq')document.body.classList.remove('etq-rolo','etq-folha');({painel,consumo,estoque,mov,hist,inv:inventario,repo,etq,cad,modelos,backup,planilha})[v]().catch(e=>$('#m').innerHTML=`<p class="err">${E(e.message)}</p>`)}
const bars=(a,lab,fmt,key,cls='')=>{const mx=Math.max(...a.map(x=>x[key]||0),1);return a.length?a.map(x=>`<div class="br"><span title="${E(x[lab])}">${E(x[lab]||'—')}</span><div class="bb ${cls}"><i style="width:${(x[key]||0)/mx*100}%"></i></div><b>${fmt(x)}</b></div>`).join(''):'<p class="muted">Sem dados no período.</p>'};
const rapidos=(fn)=>`<div class="rap"><button class="btn s o" onclick="${fn}(0)">Este mês</button><button class="btn s o" onclick="${fn}(-1)">Mês passado</button><button class="btn s o" onclick="${fn}(30)">Últimos 30 dias</button><button class="btn s o" onclick="${fn}(null)">Todo o período</button></div>`;
const rangeRap=off=>{if(off===null)return ['',''];if(off===30){const h=new Date(),a=new Date(h.getFullYear(),h.getMonth(),h.getDate()-30);return [isoData(a),isoData(h)]}return periodoMes(off)};
/* ---------- Painel ---------- */
function pPer(off){const [a,b]=rangeRap(off);PF={de:a||'2000-01-01',ate:b||isoData(new Date())};painel()}
function pAplicar(){PF={de:$('#pde').value||PF.de,ate:$('#pate').value||PF.ate};painel()}
async function painel(){const hj=isoData(new Date());if(!PF.de)PF={de:hj.slice(0,8)+'01',ate:hj};const j=await api(`dashboard?de=${PF.de}&ate=${PF.ate}`);
const mx=Math.max(...j.mensal.map(x=>Math.max(x.entradas,x.saidas)),1),mr=(l,v,cls,t)=>`<div class="br"><span>${l}</span><div class="bb ${cls}"><i style="width:${v/mx*100}%"></i></div><b>${t}</b></div>`;
$('#m').innerHTML=hero('Painel','Quantidade de saídas por setor e por item',kp('Itens cadastrados',j.n_itens)+kp('Abaixo do mínimo',j.n_abaixo,j.n_abaixo?'var(--er)':'')+kp('Lotes vencidos / a vencer (30 d)',j.n_vencidos+' / '+j.n_vencendo,j.n_vencidos?'var(--er)':'')+kp('Saídas no período',j.n_saidas))+
`<div class="card"><div class="fhead"><b>Período: ${D(PF.de)} a ${D(PF.ate)}</b><span class="muted">${j.n_entradas} entrada(s) e ${j.n_saidas} saída(s) no período</span>${fpanel(`<div class="gr"><div><label>De</label><input type="date" id="pde" value="${PF.de}"></div><div><label>Até</label><input type="date" id="pate" value="${PF.ate}"></div></div>${rapidos('pPer')}`,'<button class="btn s" onclick="pAplicar()">Aplicar</button>')}</div></div>
${j.validade.length?`<div class="card tw"><h3>Validade (vencidos e a vencer em 30 dias)</h3><table><tr><th>Item</th><th>Validade</th><th class="num">Qtd no lote</th><th>Situação</th></tr>${j.validade.map(x=>`<tr class="clk" onclick="itemPopup(${x.item_id})"><td>${E(x.nome)}<br><small>${E(x.codigo)}</small></td><td>${D(x.validade)}</td><td class="num">${Q(x.qtd)} ${E(x.unidade)}</td><td><span class="tag ${x.dias<0?'r':'w'}">${x.dias<0?'Vencido há '+(-x.dias)+' d':x.dias==0?'Vence hoje':'Vence em '+x.dias+' d'}</span></td></tr>`).join('')}</table></div>`:''}
<div class="gr2"><div class="card"><h3>Saídas por setor</h3>${bars(j.por_setor,'setor',x=>x.n+' saída(s) · '+x.itens+' item(ns)','n')}</div>
<div class="card"><h3>Itens com mais saída</h3>${bars(j.por_item,'nome',x=>Q(x.qtd)+' '+E(x.unidade)+' · '+x.n+'x','n')}</div></div>
<div class="card"><h3>Entradas × saídas por mês (nº de lançamentos)</h3>${j.mensal.length?j.mensal.map(x=>`<div style="margin:10px 0">${mr(x.mes.split('-').reverse().join('/'),x.entradas,'e',x.entradas+' entrada(s)')}${mr('',x.saidas,'',x.saidas+' saída(s)')}</div>`).join('')+'<small class="muted">Cinza = entradas · Verde = saídas (ajustes de inventário não entram)</small>':'<p class="muted">Sem movimentações.</p>'}</div>`}
/* ---------- Consumo por setor (ano / mês) ---------- */
let CF={setor:'',ano:0,mes:0,fe:'',sel:0},CD=null;
const MESES=['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'],MESES_L=['Janeiro','Fevereiro','Março','Abril','Maio','Junho','Julho','Agosto','Setembro','Outubro','Novembro','Dezembro'];
function cSet(k,v){CF[k]=(k=='setor'||k=='fe')?v:+v;if(k!='fe')CF.sel=0;if(k=='ano')CF.fe='';consumo()}
function cSel(id){CF.sel=CF.sel==id?0:id;cDraw()}
async function cPop(id){const a=CF.ano,m=CF.mes,p=n=>String(n).padStart(2,'0'),x=CD.itens.find(i=>i.id==id);if(!x)return;
try{const j=await api(`mov?tipo=saida&item=${id}&setor=${encodeURIComponent(CF.setor)}&de=${a}-${m?p(m):'01'}-01&ate=${a}-${m?p(m):'12'}-31`),r=j.mov.filter(s=>!s.inv),u=E(x.unidade),dia={},mes={};
r.forEach(s=>{const k=s.data.slice(5,7);dia[s.data]=(dia[s.data]||0)+s.qtd;mes[k]=(mes[k]||0)+s.qtd});
const dias=Object.keys(dia).sort((a,b)=>dia[b]-dia[a]),tot=r.reduce((t,s)=>t+s.qtd,0),sem=d=>new Date(d+'T12:00').toLocaleDateString('pt-BR',{weekday:'short'});
let ant='';const linhas=r.map(s=>{const k=s.data.slice(5,7);let h='';if(!m&&k!=ant){ant=k;h=`<tr><td colspan="6"><b>${MESES_L[k-1]}: ${Q(mes[k])} ${u}</b></td></tr>`}
 return h+`<tr><td>${D(s.data)}<br><small>${sem(s.data)}</small></td><td class="num"><b>${Q(s.qtd)}</b> ${u}</td><td>${E(s.setor)}</td><td>${E(s.responsavel)||'—'}${s.transportadora?'<br><small>Transp.: '+E(s.transportadora)+'</small>':''}</td><td>${E(s.nf)||'—'}${s.notas.map(n=>`<br><a href="${API}anexo/${n.id}" target="_blank">${E(n.nome)}</a>`).join('')}</td><td>${E(s.motivo)}<br><small class="muted">por ${E(s.usuario)}</small></td></tr>`}).join('');
popup(`<h2>${E(x.nome)}</h2><small class="muted">${E(x.codigo)} · ${E(CF.setor||'Todos os setores')} · ${m?MESES_L[m-1]+' de ':'Ano de '}${a}</small>
<div class="kv">${kv('Quantidade total',Q(tot)+' '+u)+kv('Saídas',r.length)+kv('Dias com consumo',dias.length)+kv('Média por dia com consumo',dias.length?Q(tot/dias.length)+' '+u:'—')+kv('Dia de maior uso',dias.length?D(dias[0])+' ('+Q(dia[dias[0]])+' '+u+')':'—')}</div>
<div class="tw"><table><tr><th>Data</th><th class="num">Qtd</th><th>Setor</th><th>Responsável</th><th>Requisição</th><th>Observação</th></tr>${linhas}</table></div>
<p><button class="btn s o" onclick="fecharPopup();CF.sel=${id};cDraw();scrollTo(0,0)">Ver gráfico mensal</button></p>`)}catch(e){alert(e.message)}}
async function consumo(){await carregar();const h=new Date();if(!CF.ano){CF.ano=h.getFullYear();CF.mes=h.getMonth()+1}
 CD=await api(`resumo-setor?setor=${encodeURIComponent(CF.setor)}&ano=${CF.ano}&mes=${CF.mes}${CF.fe?'&fechados='+CF.fe:''}`);cDraw()}
function colunas(v,un,dest){const mx=Math.max(...v,1);return `<div style="display:flex;align-items:flex-end;gap:6px;height:190px">${v.map((x,i)=>`<div style="flex:1;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%;min-width:0"><small>${x?Q(x):''}</small><div title="${MESES_L[i]}: ${Q(x)} ${E(un)}" style="width:100%;background:var(--gd);border-radius:4px 4px 0 0;height:${x/mx*78}%;min-height:${x?2:0}px;opacity:${dest&&dest!=i+1?0.4:1}"></div><small>${MESES[i]}</small></div>`).join('')}</div>`}
function cDraw(){const j=CD,u=j.itens.find(x=>x.id==CF.sel),anos=[...new Set([...j.anos,CF.ano])].sort((a,b)=>b-a),per=CF.mes?MESES_L[CF.mes-1]+' de '+CF.ano:'ano de '+CF.ano,alvo=CF.setor||'Todos os setores',tot=j.itens.reduce((s,x)=>s+x.n_periodo,0);
 const sel=(k,l,o)=>`<div><label>${l}</label><select onchange="cSet('${k}',this.value)">${o}</select></div>`,
 oSet='<option value="">Todos os setores</option>'+SETORES.map(s=>`<option ${s==CF.setor?'selected':''}>${E(s)}</option>`).join(''),
 oAno=anos.map(a=>`<option ${a==CF.ano?'selected':''}>${a}</option>`).join(''),
 oMes='<option value="0">Ano inteiro</option>'+MESES_L.map((m,i)=>`<option value="${i+1}" ${i+1==CF.mes?'selected':''}>${m}</option>`).join('');
 const v=u?u.meses:j.por_mes,un=u?u.unidade:'saída(s)',titulo=u?'Consumo mensal de '+u.nome:'Saídas por mês (nº de lançamentos)';
 const nome=x=>x.id==CF.sel?'<b>'+E(x.nome)+'</b>':E(x.nome),cel=x=>`<td>${nome(x)}<br><small>${E(x.codigo)}</small></td>`;
 const rows=j.itens.map(x=>CF.mes?`<tr class="clk" onclick="cPop(${x.id})">${cel(x)}<td class="num"><b>${Q(x.qtd_periodo)}</b> ${E(x.unidade)}</td><td class="num">${x.n_periodo}</td></tr>`
  :`<tr class="clk" onclick="cPop(${x.id})">${cel(x)}${x.meses.map(q=>`<td class="num">${q?Q(q):'—'}</td>`).join('')}<td class="num"><b>${Q(x.total)}</b> ${E(x.unidade)}</td><td class="num">${Q(x.media)}</td></tr>`).join('');
 const tabela=j.itens.length?(CF.mes?`<table><tr><th>Item</th><th class="num">Quantidade usada no mês</th><th class="num">Saídas</th></tr>${rows}</table>`
  :`<table><tr><th>Item</th>${MESES.map(m=>`<th class="num">${m}</th>`).join('')}<th class="num">Total</th><th class="num">Média/mês (${j.fechados} fechados)</th></tr>${rows}</table>`):'<p>Nenhuma saída no período.</p>';
 $('#m').innerHTML=hero('Consumo por setor','Quais itens e quantas unidades cada setor usou, por mês e por ano',kp('Setor',E(alvo))+kp('Itens usados',j.itens.length)+kp('Saídas no período',tot))+
 `<div class="card"><div class="gr">${sel('setor','Setor',oSet)}${sel('ano','Ano',oAno)}${sel('mes','Mês',oMes)}${CF.mes?'':`<div><label>Meses fechados na média</label><input type="number" min="1" max="12" value="${j.fechados}" onchange="cSet('fe',this.value)"></div>`}</div></div>
 <div class="card"><h3>${E(titulo)} — ${E(alvo)}</h3>${v.some(x=>x)?colunas(v,un,CF.mes):'<p class="muted">Sem saídas no período.</p>'}${u?'<p><button class="btn s o" onclick="cSel(0)">Voltar ao total</button></p>':'<small class="muted">Clique em um item da tabela para ver os detalhes.</small>'}</div>
 <div class="gr2"><div class="card"><h3>Itens mais usados — ${per}</h3>${bars(j.itens.slice(0,10).map(x=>({nome:x.nome,q:x.qtd_periodo,un:x.unidade})),'nome',x=>Q(x.q)+' '+E(x.un),'q')}</div>${CF.setor?'':`<div class="card"><h3>Saídas por setor — ${per}</h3>${bars(j.por_setor,'setor',x=>x.n+' saída(s) · '+x.itens+' item(ns)','n')}</div>`}</div>
 <div class="card tw"><h3>${CF.mes?'O que foi usado em '+per:'Consumo mês a mês — '+per}</h3>${tabela}</div>`}
function trChg(){const w=$('#f-tr-w'),s=$('#f-setor');if(w&&s)w.classList.toggle('hide',!(TIPO=='saida'&&N(s.value)=='transporte'))}
/* ---------- Estoque ---------- */
async function estoque(){await carregar();
$('#m').innerHTML=hero('Estoque','Saldo, custo médio e valor de cada item',kp('Itens','','','k-n')+kp('Abaixo do mínimo','','','k-b'))+`<div class="card"><div class="fhead"><input class="busca" id="q" placeholder="Buscar item, código ou local..." value="${E(EF.q)}" oninput="EF.q=this.value;tabItens()"><a class="btn o" href="${API}export/itens.csv">Exportar CSV</a>
${fpanel(`<div class="gr"><div><label>Categoria</label><select onchange="EF.cat=this.value;tabItens()"><option value="">Todas</option><option value="consumivel" ${EF.cat=='consumivel'?'selected':''}>Consumível</option><option value="outros" ${EF.cat=='outros'?'selected':''}>Outros materiais</option></select></div>
<div><label>Grupo</label><select onchange="EF.grupo=this.value;tabItens()"><option value="">Todos</option>${GRUPOS.map(g=>`<option ${g==EF.grupo?'selected':''}>${E(g)}</option>`).join('')}</select></div>
<div><label>Localização</label><select onchange="EF.loc=this.value;tabItens()"><option value="">Todas</option>${LOCAIS.map(l=>`<option ${l==EF.loc?'selected':''}>${E(l)}</option>`).join('')}</select></div></div><label class="ck" style="margin-top:10px"><input type="checkbox" ${EF.so?'checked':''} onchange="EF.so=this.checked;tabItens()"> só abaixo do mínimo</label>`,`<button class="btn s o" onclick="EF={so:false,cat:'',loc:'',grupo:'',q:''};estoque()">Limpar filtros</button>`)}</div><div class="tw" id="tb"></div></div>`;tabItens()}
function tabItens(){const q=N(EF.q),rows=ITENS.filter(i=>N(i.codigo+' '+i.nome+' '+i.localizacao).includes(q)&&(!EF.so||i.abaixo)&&(!EF.cat||(EF.cat=='consumivel')==(i.categoria=='consumivel'))&&(!EF.grupo||i.grupo==EF.grupo)&&(!EF.loc||i.localizacao==EF.loc));
$('#k-n').textContent=rows.length;$('#k-b').textContent=rows.filter(i=>i.abaixo).length;setCnt([EF.so,EF.cat,EF.grupo,EF.loc].filter(Boolean).length);
$('#tb').innerHTML=rows.length?`<table><tr><th>Código</th><th>Item</th><th>Local</th><th class="num">Saldo</th><th class="num">Mínimo</th><th class="num">Custo médio</th><th class="num">Valor</th><th></th></tr>${rows.map(i=>`<tr class="clk" onclick="itemPopup(${i.id})"><td>${E(i.codigo)}</td><td>${E(i.nome)}${i.categoria=='consumivel'?' <span class="tag an">Consumível</span>':''}${i.grupo?'<br><small class="muted">'+E(i.grupo)+'</small>':''}</td><td>${E(i.localizacao)}</td><td class="num"><b>${Q(i.saldo)}</b> ${E(i.unidade)}</td><td class="num">${Q(i.minimo)}</td><td class="num">${R(i.custo)}</td><td class="num">${R(i.valor_estoque)}</td><td><span class="tag ${i.abaixo?'r':'ok'}">${i.abaixo?'Abaixo do mínimo':'OK'}</span></td></tr>`).join('')}</table>`:'<p>Nenhum item encontrado.</p>'}
/* ---------- Popup do item / lançamento ---------- */
const kv=(t,v)=>`<div>${t}<b>${v}</b></div>`;
async function itemPopup(id,movId){try{const j=await api('item/'+id+'/resumo'),i=j.item,m=movId?MOVS.find(x=>x.id==movId):null,u=E(i.unidade);
let h=`<h2>${E(i.nome)}</h2><small class="muted">${E(i.codigo)}${i.localizacao?' · Local: '+E(i.localizacao):''}${i.categoria=='consumivel'?' · Consumível ('+i.validade_dias+' dias de validade)':''}</small>`;
if(m)h+=`<h3 style="margin:14px 0 0">Este lançamento</h3><div class="kv">${kv('Tipo',m.tipo=='entrada'?'Entrada':'Saída')+kv('Data',D(m.data))+kv('Quantidade',Q(m.qtd)+' '+u)+kv('Valor unitário',R(m.valor_unit))+kv('Total',R(m.qtd*m.valor_unit))+(m.validade?kv('Validade',D(m.validade)):'')+kv(m.tipo=='entrada'?'Fornecedor':'Setor',E(m.tipo=='entrada'?m.fornecedor:m.setor)||'—')+kv(m.tipo=='entrada'?'Nota fiscal':'Requisição',(m.nf?(m.tipo=='entrada'?'NF ':'Nº ')+E(m.nf):'—')+(m.notas&&m.notas.length?'<br><span style="font-size:12px;font-weight:400">'+m.notas.map(n=>`<a href="${API}anexo/${n.id}" target="_blank">${E(n.nome)}</a>`).join('<br>')+'</span>':(m.inv?'':'<br><span style="font-size:12px;font-weight:400" class="muted">sem anexo</span>')))+kv('Lançado por',E(m.usuario))+kv('Registrado em',E(m.criado_em))}</div>${m.motivo?`<p><b>Motivo/obs.:</b> ${E(m.motivo)}</p>`:''}`;
h+=`<h3 style="margin:14px 0 0">Situação do item</h3><div class="kv">${kv('Saldo atual',Q(i.saldo)+' '+u)+kv('Estoque mínimo',Q(i.minimo))+kv('Custo médio',R(i.custo))+kv('Consumo (30 dias)',Q(j.consumo_30)+' '+u)+kv('Consumo (90 dias)',Q(j.consumo_90)+' '+u)+kv('Consumo mensal médio',Q(j.taxa)+' '+u)+kv('Cobertura estimada',j.cobertura_dias==null?'—':j.cobertura_dias+' dias')+kv('Total de entradas',Q(j.total_entradas)+' '+u)+kv('Total de saídas',Q(j.total_saidas)+' '+u)+kv('Última compra',j.ultima?Q(j.ultima.qtd)+' '+u+' em '+D(j.ultima.data):'—')}</div>`;
if(j.lotes.some(l=>l.validade))h+=`<h3 style="margin:14px 0 4px">Lotes e validades</h3><table><tr><th>Validade</th><th class="num">Saldo do lote</th></tr>${j.lotes.map(l=>`<tr><td>${l.validade?D(l.validade):'sem validade'}</td><td class="num">${Q(l.qtd)} ${u}</td></tr>`).join('')}</table>`;
h+=`<h3 style="margin:14px 0 4px">Últimas movimentações</h3><div class="tw"><table><tr><th>Data</th><th>Tipo</th><th class="num">Qtd</th><th>Setor / Fornecedor</th><th>Usuário</th></tr>${j.movs.map(x=>`<tr><td>${D(x.data)}</td><td><span class="tag ${x.tipo=='entrada'?'ok':'w'}">${x.inv?'Inventário':x.tipo=='entrada'?'Entrada':'Saída'}</span></td><td class="num">${Q(x.qtd)} ${u}</td><td>${E(x.tipo=='entrada'?x.fornecedor:x.setor)}</td><td>${E(x.usuario)}</td></tr>`).join('')||'<tr><td colspan="5">Sem movimentações.</td></tr>'}</table></div>`;
h+=`<div style="margin-top:14px"><button class="btn s" onclick="etqItem(${i.id})">${ico('etq')} Imprimir etiqueta deste item</button></div>`;popup(h)}catch(e){alert(e.message)}}
/* ---------- Movimentar ---------- */
async function mov(){await carregar();const hj=isoData(new Date());
$('#m').innerHTML=hero('Movimentar','Entradas (compras) e saídas (consumo por setor)')+`<div class="seg"><button id="t-entrada" onclick="setTipo('entrada')">Entrada</button><button id="t-saida" onclick="setTipo('saida')">Saída</button></div>
<div class="card"><div class="gr"><div style="grid-column:span 2"><label>Item</label><input id="f-busca" placeholder="Filtrar por nome ou código (ou leia o código de barras e tecle Enter)" oninput="montaItens()" style="margin-bottom:6px"><select id="f-item" size="5" onchange="infoItem()"></select><small id="info"></small></div>
<div><label>Data</label><input type="date" id="f-data" value="${hj}"></div><div><label>Quantidade</label><input type="number" step="any" min="0" id="f-qtd"></div>
<div class="e"><label>Valor unitário (R$)</label><input type="number" step="0.01" min="0" id="f-vu"></div><div class="e"><label>Validade</label><input type="date" id="f-val"><small class="muted" id="f-val-d"></small></div><div class="e"><label>Nº da nota fiscal</label><input id="f-nf"></div><div class="e"><label>Fornecedor</label><input id="f-forn" list="dl-forn" placeholder="Digite o fornecedor"><datalist id="dl-forn">${FORN.map(x=>`<option value="${E(x)}">`).join('')}</datalist></div>
<div class="s"><label>Setor de destino</label><input id="f-setor" list="dl-set" placeholder="Digite o setor" oninput="trChg()"><datalist id="dl-set">${SETORES.map(s=>`<option value="${E(s)}">`).join('')}</datalist></div><div class="s"><label>Nº da requisição</label><input id="f-req"></div><div class="s"><label>Responsável</label><input id="f-resp" placeholder="Quem retirou"></div><div id="f-tr-w" class="hide"><label>Transportadora</label><input id="f-tr"></div><div class="s" style="grid-column:span 2"><label>Motivo / observação</label><input id="f-motivo"></div></div>
<div id="novo" class="hide" style="margin-top:16px;padding-top:14px;border-top:1px solid var(--l)"><h3 style="margin-top:0">Novo item — primeira entrada</h3><div class="gr"><div><label>Código</label><input id="n-cod"><small>Gerado automaticamente. Apague e digite o código do fabricante, se preferir.</small></div><div style="grid-column:span 2"><label>Nome do item</label><input id="n-nome"></div>
<div><label>Unidade</label>${selNovo('n-un',UNIDS,'un','Selecione...')}</div><div><label>Estoque mínimo</label><input type="number" step="any" min="0" id="n-min" value="0"></div><div><label>Localização</label>${selNovo('n-loc',LOCAIS,'','Sem localização')}</div>
<div><label>Categoria</label><select id="n-cat" onchange="$('#n-vd-w').classList.toggle('hide',this.value!='consumivel')"><option value="">Material / outros (sem validade)</option><option value="consumivel">Consumível (tem validade)</option></select></div><div id="n-vd-w" class="hide"><label>Validade (dias)</label><input type="number" min="1" step="1" id="n-vd" placeholder="Ex.: 180"></div></div></div>
<div class="e" style="margin:14px 0"><label>Notas fiscais (PDF, XML, PNG, JPG - até 20 MB cada)</label><input type="file" id="f-files" multiple accept=".pdf,.xml,.png,.jpg,.jpeg"></div>
<div class="s" style="margin:14px 0"><label>Requisição dos itens (PDF, foto ou XML - até 20 MB cada)</label><input type="file" id="f-reqs" multiple accept=".pdf,.xml,.png,.jpg,.jpeg"></div>
<div style="margin-top:14px;display:flex;gap:14px;align-items:center;flex-wrap:wrap"><button class="btn" onclick="salvarMov()">Registrar</button><label class="ck" style="margin:0"><input type="checkbox" id="f-lote" ${LOTE?'checked':''} onchange="LOTE=this.checked;LCTX=false;try{localStorage.setItem('nx-lote',LOTE?1:0)}catch(e){}"> Lote rápido (mantém tipo, setor, requisição e responsável)</label></div><small class="muted">Enter = próximo campo · Ctrl+Enter = registrar · F2 = entrada/saída · Esc = novo lançamento (limpa tudo) · ↑/↓ = escolher item</small><div class="err" id="fe"></div><div class="okm" id="fo"></div></div><div class="card hide" id="sess"></div>`;setTipo(TIPO);$('#m').onkeydown=mvKey;
try{const p=JSON.parse(localStorage.getItem('nx-mv')||'{}');$('#f-setor').value=p.setor||'';$('#f-forn').value=p.forn||'';$('#f-resp').value=p.resp||''}catch(e){}
trChg();mvSess();$('#f-busca').focus()}
function setTipo(t){TIPO=t;setTimeout(trChg);['entrada','saida'].forEach(x=>$('#t-'+x).classList.toggle('on',x==t));document.querySelectorAll('.e').forEach(e=>e.classList.toggle('hide',t!='entrada'));document.querySelectorAll('.s').forEach(e=>e.classList.toggle('hide',t!='saida'));montaItens()}
function montaItens(){const q=N($('#f-busca').value),atual=$('#f-item').value,l=ITENS.filter(i=>!q||N(i.codigo+' '+i.nome).includes(q));
$('#f-item').innerHTML=`<option value="">${l.length?'Selecione o item...':'Nenhum item encontrado'}</option>${TIPO=='entrada'?'<option value="__novo">+ Novo item (primeira entrada)</option>':''}${l.map(i=>`<option value="${i.id}">${E(i.codigo)} — ${E(i.nome)}</option>`).join('')}`;
if([...$('#f-item').options].some(o=>o.value==atual))$('#f-item').value=atual;infoItem()}
function buscaKey(e){if(e.key!='Enter')return;e.preventDefault();const v=N($('#f-busca').value),l=ITENS.filter(i=>N(i.codigo+' '+i.nome).includes(v)),i=ITENS.find(x=>N(x.codigo)==v)||(l.length==1?l[0]:null);if(i){$('#f-item').value=i.id;infoItem();$('#f-qtd').focus()}}
function infoItem(){const v=$('#f-item').value,i=ITENS.find(x=>x.id==v);$('#novo').classList.toggle('hide',v!='__novo'||TIPO!='entrada');
if(v=='__novo'&&!$('#n-cod').value)api('proximo-codigo').then(j=>{if(!$('#n-cod').value)$('#n-cod').value=j.codigo});
$('#info').textContent=i?`Saldo atual: ${Q(i.saldo)} ${i.unidade}${i.localizacao?' · Local: '+i.localizacao:''}`:'';
const d=$('#f-val-d');if(d)d.textContent=i&&i.categoria=='consumivel'?`Item consumível: se deixar em branco, a validade será a data + ${i.validade_dias} dias.`:''}
/* ---------- Lançamento rápido (teclado) ---------- */
function mvSeq(){const novo=$('#f-item').value=='__novo',n=novo?['n-nome']:[];
 if(LCTX)return ['f-busca'].concat(n,['f-qtd'],TIPO=='entrada'?['f-vu']:[]);
 return ['f-busca'].concat(n,['f-qtd'],TIPO=='entrada'?['f-vu','f-nf','f-forn']:['f-setor','f-req','f-resp'].concat($('#f-tr-w').classList.contains('hide')?[]:['f-tr']))}
function mvNext(id){const q=mvSeq(),i=q.indexOf(id);if(i<0||i==q.length-1)return salvarMov();const e=$('#'+q[i+1]);e.focus();if(e.select)e.select()}
function mvPick(){const s=$('#f-item'),v=N($('#f-busca').value.trim());if(!v&&!s.value)return false;
 const l=ITENS.filter(i=>N(i.codigo+' '+i.nome).includes(v)),ex=ITENS.find(x=>N(x.codigo)==v),at=l.find(x=>x.id==s.value),i=ex||at||l[0];
 if(i){s.value=i.id;infoItem();return true}
 if(TIPO=='entrada'){s.value='__novo';infoItem();return true}
 $('#fe').textContent='Item não encontrado';return false}
function mvSetor(){const e=$('#f-setor'),v=N(e.value.trim());if(!v)return false;const m=SETORES.find(x=>N(x)==v)||SETORES.find(x=>N(x).startsWith(v))||SETORES.find(x=>N(x).includes(v));
 if(!m){$('#fe').textContent='Setor não encontrado';return false}e.value=m;trChg();return true}
function mvLimpa(t){['f-busca','f-qtd','f-vu','f-val','n-cod','n-nome'].forEach(i=>$('#'+i).value='');$('#f-files').value=$('#f-reqs').value='';
 if(t){['f-nf','f-forn','f-setor','f-req','f-resp','f-tr','f-motivo'].forEach(i=>$('#'+i).value='');LCTX=false;trChg()}
 $('#f-item').value='';montaItens();$('#f-busca').focus()}
function mvSess(){const e=$('#sess');if(!e)return;e.classList.toggle('hide',!SESS.length);
 e.innerHTML=SESS.length?`<h3 style="margin-top:0">Lançado nesta sessão (${SESS.length})</h3><table><tr><th>Tipo</th><th>Item</th><th class="num">Qtd</th><th>Setor / Fornecedor</th><th class="num">Saldo</th></tr>${SESS.slice(0,15).map(x=>`<tr><td><span class="tag ${x.t=='entrada'?'ok':'w'}">${x.t=='entrada'?'Entrada':'Saída'}</span></td><td>${E(x.nome)}</td><td class="num">${Q(x.qtd)} ${E(x.un)}</td><td>${E(x.dest)}</td><td class="num">${Q(x.saldo)}</td></tr>`).join('')}</table>`:''}
function mvKey(e){const t=e.target,id=t.id;
 if(e.key=='F2'){e.preventDefault();LCTX=false;setTipo(TIPO=='entrada'?'saida':'entrada');$('#f-busca').focus();return}
 if(e.key=='Escape'&&!document.getElementById('pp')){mvLimpa(1);return}
 if(e.ctrlKey&&e.key=='Enter'){e.preventDefault();if(id=='f-setor'&&!mvSetor())return;salvarMov();return}
 if(id=='f-busca'&&(e.key=='ArrowDown'||e.key=='ArrowUp')){e.preventDefault();const s=$('#f-item'),o=[...s.options].filter(x=>x.value&&x.value!='__novo'),i=o.indexOf(s.selectedOptions[0]),n=o[Math.max(0,Math.min(o.length-1,i+(e.key=='ArrowDown'?1:-1)))];if(n){s.value=n.value;infoItem()}return}
 if(e.key!='Enter'||t.tagName=='BUTTON'||t.type=='file'||t.type=='checkbox')return;
 e.preventDefault();$('#fe').textContent='';
 if(id=='f-busca'&&!mvPick())return;
 if(id=='f-setor'&&!mvSetor())return;
 mvNext(id)}
async function salvarMov(){if(salvarMov.b)return;$('#fe').textContent=$('#fo').textContent='';const v=$('#f-item').value;if(!v)return $('#fe').textContent='Selecione o item';
const b={tipo:TIPO,data:$('#f-data').value,qtd:$('#f-qtd').value,valor_unit:$('#f-vu').value,validade:$('#f-val').value,nf:TIPO=='entrada'?$('#f-nf').value:$('#f-req').value,fornecedor:$('#f-forn').value.trim(),setor:$('#f-setor').value.trim(),responsavel:$('#f-resp').value,transportadora:$('#f-tr').value,motivo:$('#f-motivo').value};
if(TIPO=='saida'){const s=SETORES.find(x=>N(x)==N(b.setor));if(s)b.setor=s}
if(v=='__novo')b.novo_item={codigo:$('#n-cod').value.trim(),nome:$('#n-nome').value,unidade:vSel('n-un')||'un',minimo:$('#n-min').value,localizacao:vSel('n-loc'),categoria:$('#n-cat').value,validade_dias:$('#n-vd').value};else b.item_id=+v;
salvarMov.b=1;
try{const j=await api('mov','POST',b);let falhas=0;for(const f of $(TIPO=='entrada'?'#f-files':'#f-reqs').files){const r=await fetch(API+'anexo/'+j.id+'?nome='+encodeURIComponent(f.name),{method:'POST',body:f});if(!r.ok)falhas++}
 if(v=='__novo')await carregar();else{const it=ITENS.find(x=>x.id==b.item_id);if(it)it.saldo=j.saldo}
 SESS.unshift({t:TIPO,nome:j.nome,qtd:+b.qtd,un:j.unidade,saldo:j.saldo,dest:TIPO=='entrada'?b.fornecedor:b.setor});
 try{localStorage.setItem('nx-mv',JSON.stringify({setor:b.setor||($('#f-setor').value),forn:b.fornecedor,resp:b.responsavel}))}catch(e){}
 LCTX=LOTE;mvLimpa(!LOTE);mvSess();
 $('#fo').textContent=(j.codigo_novo?`Item criado com o código ${j.codigo_novo}. `:'')+`Registrado. Saldo de ${j.nome}: ${Q(j.saldo)} ${j.unidade}`+(falhas?` (${falhas} anexo(s) não enviado(s))`:'')}
catch(e){$('#fe').textContent=e.message}finally{salvarMov.b=0}}
/* ---------- Histórico ---------- */
function hPer(off){const [a,b]=rangeRap(off);HF.de=a;HF.ate=b;$('#hd').value=a;$('#ha').value=b;hist2()}
async function hist(){await carregar();
$('#m').innerHTML=hero('Histórico','Entradas e saídas, com notas fiscais anexadas (clique em um lançamento para ver os detalhes)',kp('Lançamentos','','','h1')+kp('Entradas','','','h2')+kp('Saídas (consumo)','','','h3')+kp('Saldo atual','','','h4'))+`<div class="card"><div class="fhead"><input class="busca" id="hq" placeholder="Buscar item, NF, fornecedor..." value="${E(HF.q)}" oninput="HF.q=this.value;tabHist()"><a class="btn o" id="hcsv">Exportar CSV</a>
${fpanel(`<div class="gr"><div style="grid-column:span 2"><label>Item</label><select onchange="HF.item=this.value;hist2()"><option value="">Todos os itens</option>${ITENS.map(i=>`<option value="${i.id}" ${i.id==HF.item?'selected':''}>${E(i.codigo)} — ${E(i.nome)}</option>`).join('')}</select></div>
<div><label>Tipo</label><select onchange="HF.tipo=this.value;hist2()"><option value="">Todos</option><option value="entrada" ${HF.tipo=='entrada'?'selected':''}>Entradas</option><option value="saida" ${HF.tipo=='saida'?'selected':''}>Saídas</option></select></div>
<div><label>Setor</label><select onchange="HF.setor=this.value;hist2()"><option value="">Todos</option>${SETORES.map(s=>`<option ${s==HF.setor?'selected':''}>${E(s)}</option>`).join('')}</select></div>
<div><label>De</label><input type="date" id="hd" value="${HF.de}" onchange="HF.de=this.value;hist2()"></div><div><label>Até</label><input type="date" id="ha" value="${HF.ate}" onchange="HF.ate=this.value;hist2()"></div></div>${rapidos('hPer')}`,`<button class="btn s o" onclick="HF={item:'',tipo:'',setor:'',de:'',ate:'',q:''};hist()">Limpar filtros</button>`)}</div><div class="tw" id="tb"></div></div>`;hist2()}
function filtroH(){return `item=${HF.item}&tipo=${HF.tipo}&setor=${encodeURIComponent(HF.setor)}&de=${HF.de}&ate=${HF.ate}`}
async function hist2(){MOVS=(await api('mov?'+filtroH())).mov;$('#hcsv').href=API+'export/mov.csv?'+filtroH();tabHist()}
function rowClick(e,id,item){if(e.target.closest('a,button,label,input'))return;itemPopup(item,id)}
function tabHist(){const q=N(HF.q),rows=MOVS.filter(r=>N(r.item+' '+r.codigo+' '+r.nf+' '+r.fornecedor+' '+r.motivo).includes(q));
const ent=rows.filter(r=>r.tipo=='entrada'&&!r.inv),sai=rows.filter(r=>r.tipo=='saida'&&!r.inv),it=ITENS.find(x=>x.id==HF.item),un=it?' '+it.unidade:'',soma=a=>a.reduce((s,r)=>s+r.qtd,0);
$('#h1').textContent=rows.length;$('#h2').textContent=it?Q(soma(ent))+un:ent.length+' lanç.';
let c3=it?Q(soma(sai))+un:sai.length+' lanç.';if(it&&HF.de&&HF.ate){const dias=Math.max(1,(new Date(HF.ate)-new Date(HF.de))/864e5+1);c3+=` · ${Q(soma(sai)/(dias/30))}/mês`}
$('#h3').textContent=c3;$('#h4').textContent=it?Q(it.saldo)+un:'—';setCnt([HF.item,HF.tipo,HF.setor,HF.de,HF.ate].filter(Boolean).length);
$('#tb').innerHTML=rows.length?`<table><tr><th>Data</th><th>Tipo</th><th>Item</th><th class="num">Qtd</th><th class="num">Valor unit.</th><th class="num">Total</th><th>Validade</th><th>Setor / Fornecedor</th><th>Nota fiscal / Requisição</th><th>Usuário</th><th></th></tr>${rows.map(r=>`<tr class="clk" onclick="rowClick(event,${r.id},${r.item_id})"><td>${D(r.data)}</td><td><span class="tag ${r.inv?'an':r.tipo=='entrada'?'ok':'w'}">${r.inv?'Inventário':r.tipo=='entrada'?'Entrada':'Saída'}</span></td><td>${E(r.item)}<br><small>${E(r.codigo)}</small></td><td class="num">${Q(r.qtd)} ${E(r.unidade)}</td><td class="num">${R(r.valor_unit)}</td><td class="num">${R(r.qtd*r.valor_unit)}</td><td>${D(r.validade)}</td><td>${E(r.tipo=='entrada'?r.fornecedor:r.setor)}${r.responsavel?'<br><small>Resp.: '+E(r.responsavel)+'</small>':''}${r.transportadora?'<br><small>Transp.: '+E(r.transportadora)+'</small>':''}${r.motivo?`<br><small>${E(r.motivo)}</small>`:''}</td>
<td>${r.nf?(r.tipo=='entrada'?'NF ':'Req. ')+E(r.nf)+'<br>':''}${r.notas.map(n=>`<a href="${API}anexo/${n.id}" target="_blank">${E(n.nome)}</a>${ADM?` <a href="#" onclick="delNota(${n.id});return false">✕</a>`:''}`).join('<br>')}${!r.inv?`<br><label class="btn s o" style="display:inline-block;margin:4px 0 0;cursor:pointer">${r.tipo=='entrada'?'+ NF':'+ Requisição'}<input type="file" hidden accept=".pdf,.xml,.png,.jpg,.jpeg" onchange="anexar(${r.id},this)"></label>`:''}</td><td>${E(r.usuario)}</td><td>${ADM?`<button class="btn s o" onclick="delMov(${r.id})">Excluir</button>`:''}</td></tr>`).join('')}</table>${MOVS.length>=1000?'<p class="muted">Mostrando as 1000 mais recentes; use os filtros de data.</p>':''}`:'<p>Nenhuma movimentação encontrada.</p>'}
async function anexar(id,el){const f=el.files[0];if(!f)return;const r=await fetch(API+'anexo/'+id+'?nome='+encodeURIComponent(f.name),{method:'POST',body:f});if(!r.ok)alert((await r.json()).erro);hist2()}
async function delNota(i){if(confirm('Remover este arquivo?')){await api('anexo/'+i,'DELETE');hist2()}}
async function delMov(i){if(confirm('Excluir esta movimentação? O saldo será recalculado.')){try{await api('mov/'+i,'DELETE');hist2()}catch(e){alert(e.message)}}}
/* ---------- Inventário ---------- */
async function inventario(){await carregar();
$('#m').innerHTML=hero('Inventário','Conte o produto na prateleira e digite a quantidade: o sistema lança a diferença como ajuste',kp('Itens',ITENS.length))+`<div class="card"><div class="fhead"><input class="busca" id="vq" placeholder="Buscar item, código ou local..." value="${E(VF.q)}" oninput="VF.q=this.value;tabInv()">
${fpanel(`<div class="gr"><div><label>Localização</label><select onchange="VF.loc=this.value;tabInv()"><option value="">Todas</option>${LOCAIS.map(l=>`<option ${l==VF.loc?'selected':''}>${E(l)}</option>`).join('')}</select></div></div>`,`<button class="btn s o" onclick="VF={q:'',loc:''};inventario()">Limpar filtros</button>`)}</div><div class="okm" id="inv-ok"></div><div class="err" id="inv-er"></div><div class="tw" id="tb"></div></div>`;tabInv()}
function tabInv(){const q=N(VF.q),rows=ITENS.filter(i=>N(i.codigo+' '+i.nome+' '+i.localizacao).includes(q)&&(!VF.loc||i.localizacao==VF.loc));setCnt(VF.loc?1:0);
$('#tb').innerHTML=rows.length?`<table><tr><th>Código</th><th>Item</th><th>Local</th><th class="num">Saldo no sistema</th><th style="width:150px">Quantidade contada</th><th class="num">Diferença</th><th></th></tr>${rows.map(i=>`<tr><td>${E(i.codigo)}</td><td>${E(i.nome)}</td><td>${E(i.localizacao)}</td><td class="num"><b>${Q(i.saldo)}</b> ${E(i.unidade)}</td><td><input type="number" step="any" min="0" id="ct-${i.id}" oninput="invDif(${i.id})" onkeydown="if(event.key=='Enter')invSalvar(${i.id})"></td><td class="num" id="df-${i.id}">—</td><td><button class="btn s" onclick="invSalvar(${i.id})">Registrar</button></td></tr>`).join('')}</table>`:'<p>Nenhum item encontrado.</p>'}
function invDif(id){const i=ITENS.find(x=>x.id==id),v=$('#ct-'+id).value,el=$('#df-'+id);if(v===''){el.textContent='—';el.style.color='';return}const d=Math.round((+v-i.saldo)*1e4)/1e4;el.textContent=d==0?'sem diferença':(d>0?'+':'')+Q(d)+' '+i.unidade;el.style.color=d==0?'':d>0?'var(--gd)':'var(--er)'}
async function invSalvar(id){const i=ITENS.find(x=>x.id==id),v=$('#ct-'+id).value;$('#inv-ok').textContent=$('#inv-er').textContent='';if(v==='')return $('#inv-er').textContent='Digite a quantidade contada de "'+i.nome+'"';
const d=Math.round((+v-i.saldo)*1e4)/1e4;if(!confirm(d==0?`Confirmar que "${i.nome}" está certo (${Q(i.saldo)} ${i.unidade})?`:`Registrar a contagem de "${i.nome}"?\nSistema: ${Q(i.saldo)} ${i.unidade}\nContado: ${Q(+v)} ${i.unidade}\nAjuste: ${d>0?'+':''}${Q(d)} ${i.unidade}`))return;
try{const j=await api('inventario','POST',{item_id:id,contado:v});await carregar();tabInv();$('#inv-ok').textContent=j.dif==0?`${j.nome}: contagem confere, nenhum ajuste necessário.`:`${j.nome}: ajuste de ${j.dif>0?'+':''}${Q(j.dif)} ${j.unidade} registrado. Novo saldo: ${Q(j.saldo)} ${j.unidade}.`}catch(e){$('#inv-er').textContent=e.message}}
/* ---------- Reposição ---------- */
async function repo(){const meses=$('#mc')?.value||1,j=await api('reposicao?meses='+meses);
$('#m').innerHTML=hero('Reposição','Itens abaixo do estoque mínimo e estimativa de compra',kp('Itens a repor',j.itens.length,j.itens.length?'var(--er)':''))+`<div class="card"><div class="fhead"><b>Cobertura: ${Q(meses)} mês(es)</b><a class="btn" target="_blank" href="${API}reposicao.pdf?meses=${meses}">Gerar PDF</a>${ADM?`<button class="btn o" onclick="go('modelos')">Personalizar modelos</button>`:''}
${fpanel(`<div class="gr"><div><label>Meses de cobertura</label><input type="number" id="mc" min="0" step="0.5" value="${meses}"></div></div>`,'<button class="btn s" onclick="repo()">Aplicar</button>')}</div><div class="tw">${j.itens.length?`<table><tr><th>Item</th><th class="num">Atual</th><th class="num">Mínimo</th><th>Última compra</th><th class="num">Consumido desde então</th><th class="num">Consumo mensal</th><th class="num">Sugestão de compra</th></tr>${j.itens.map(i=>`<tr><td>${E(i.nome)}<br><small>${E(i.codigo)}</small></td><td class="num">${Q(i.saldo)} ${E(i.unidade)}</td><td class="num">${Q(i.minimo)}</td><td>${i.ultima?Q(i.ultima.qtd)+' '+E(i.unidade)+' em '+D(i.ultima.data):'—'}</td><td class="num">${i.ultima?Q(i.consumido)+(i.dias==0?' (hoje)':' em '+i.dias+' d'):'—'}</td><td class="num">${Q(i.taxa)}</td><td class="num"><b>${Q(i.sugestao)} ${E(i.unidade)}</b><br><small class="muted" style="white-space:normal;display:block;max-width:260px">${E(i.calculo)}</small></td></tr>`).join('')}</table>`:'<p>Nenhum item abaixo do mínimo.</p>'}</div></div>
<small class="muted">Sugestão = consumo médio mensal × meses de cobertura + (mínimo − atual), arredondada para cima. Consumo mensal = saídas dos últimos 30 a 90 dias, conforme o histórico do item (ajustes de inventário não contam). Sem consumo registrado, repete a última compra.</small>`}
/* ---------- Etiquetas de código de barras ---------- */
const C128='212222,222122,222221,121223,121322,131222,122213,122312,132212,221213,221312,231212,112232,122132,122231,113222,123122,123221,223211,221132,221231,213212,223112,312131,311222,321122,321221,312212,322112,322211,212123,212321,232121,111323,131123,131321,112313,132113,132311,211313,231113,231311,112133,112331,132131,113123,113321,133121,313121,211331,231131,213113,213311,213131,311123,311321,331121,312113,312311,332111,314111,221411,431111,111224,111422,121124,121421,141122,141221,112214,112412,122114,122411,142112,142211,241211,221114,413111,241112,134111,111242,121142,121241,114212,124112,124211,411212,421112,421211,212141,214121,412121,111143,111341,131141,114113,114311,411113,411311,113141,114131,311141,411131,211412,211214,211232,2331112'.split(',');
/* Code 128 (subconjunto B; subconjunto C quando o código é só números em quantidade par). Devolve as larguras barra/espaço em módulos. */
function code128(txt){txt=String(txt??'').normalize('NFD').replace(/[̀-ͯ]/g,'').replace(/[^\x20-\x7e]/g,'-');if(!txt)txt=' ';
 const vals=[];let start;
 if(/^\d+$/.test(txt)&&txt.length%2==0&&txt.length>=4){start=105;for(let i=0;i<txt.length;i+=2)vals.push(+txt.slice(i,i+2))}
 else{start=104;for(const ch of txt)vals.push(ch.charCodeAt(0)-32)}
 let sum=start;vals.forEach((v,i)=>sum+=v*(i+1));
 const seq=[start,...vals,sum%103,106],w=[];seq.forEach(v=>{for(const d of C128[v])w.push(+d)});return w}
const QZ=10; /* zona de silêncio: 10 módulos de cada lado */
function code128svg(txt){const w=code128(txt),tot=w.reduce((a,b)=>a+b,0)+2*QZ;let x=QZ,d='';
 w.forEach((l,i)=>{if(i%2==0)d+=`M${x} 0h${l}v10h-${l}z`;x+=l});
 return {svg:`<svg class="bc" viewBox="0 0 ${tot} 10" preserveAspectRatio="none" shape-rendering="crispEdges" xmlns="http://www.w3.org/2000/svg"><path d="${d}" fill="#000"/></svg>`,modulos:tot}}
const ETQ_MODELOS={padrao:'Nome + código de barras',simples:'Somente código de barras',completa:'Completa (nome, local, unidade e código)',prateleira:'Prateleira (nome grande + local)'};
const ETQ_TAMS=[[30,20],[40,25],[50,30],[60,40],[80,50],[100,50],[100,70],[100,150]];
let ETQ={sel:{},cop:{},modelo:'padrao',tam:'50x30',w:50,h:30,papel:'rolo',q:''};
try{Object.assign(ETQ,JSON.parse(localStorage.getItem('nx-etq')||'{}'),{sel:{},cop:{},q:''})}catch(e){}
function etqSalva(){try{localStorage.setItem('nx-etq',JSON.stringify({modelo:ETQ.modelo,tam:ETQ.tam,w:ETQ.w,h:ETQ.h,papel:ETQ.papel}))}catch(e){}}
function etqDim(){if(ETQ.tam=='custom')return [Math.min(300,Math.max(15,+ETQ.w||50)),Math.min(300,Math.max(10,+ETQ.h||30))];const [w,h]=ETQ.tam.split('x').map(Number);return [w,h]}
function etqItens(){return ITENS.filter(i=>ETQ.sel[i.id]>0).map(i=>({it:i,n:ETQ.sel[i.id]}))}
function etqHtml(it,W,H,modelo){const pad=+Math.max(1,Math.min(W,H)*0.06).toFixed(2),fs=+Math.max(2.3,Math.min(H*0.15,W*0.075)).toFixed(2),cs=+Math.max(2.1,fs*0.82).toFixed(2),b=code128svg(it.codigo),nome=E(it.nome),cod=E(it.codigo),loc=it.localizacao?E(it.localizacao):'';
 const fm=(m)=>`font-size:${m}mm`;let inner,cls='etq';
 if(modelo=='simples')inner=`${b.svg}<div class="c" style="${fm(cs)}">${cod}</div>`;
 else if(modelo=='completa')inner=`<div class="n" style="${fm(fs)}">${nome}</div><div class="m" style="${fm(cs*0.9)}">${loc?'Local: '+loc+' · ':''}Un.: ${E(it.unidade)}</div>${b.svg}<div class="c" style="${fm(cs)}">${cod}</div>`;
 else if(modelo=='prateleira'){cls+=' pr';const bigs=+Math.max(3,Math.min(H*0.2,W*0.11)).toFixed(2);inner=`<div class="big" style="${fm(bigs)}">${nome}</div>${loc?`<div class="n" style="${fm(bigs*0.78)}">${loc}</div>`:''}<div style="flex:0 0 38%;display:flex;flex-direction:column;margin-top:.8mm">${b.svg}<div class="c" style="${fm(cs)};text-align:center">${cod}</div></div>`}
 else inner=`<div class="n" style="${fm(fs)}">${nome}</div>${b.svg}<div class="c" style="${fm(cs)}">${cod}</div>`;
 return `<div class="${cls}" style="width:${W}mm;height:${H}mm;padding:${pad}mm;gap:.5mm">${inner}</div>`}
async function etq(){await carregar();document.body.classList.remove('etq-rolo','etq-folha');
 $('#m').innerHTML=hero('Etiquetas','Gere etiquetas com código de barras (Code 128) para imprimir',kp('Itens selecionados','0','','e-n')+kp('Etiquetas a imprimir','0','','e-t'))+`<div class="etq-grid" id="etq-ui"><div class="card"><h3 style="margin-top:0">1. Escolha os itens</h3><div class="bar"><input id="e-q" placeholder="Buscar item, código ou local..." oninput="ETQ.q=this.value;etqLista()"></div>
<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px"><button class="btn s o" onclick="etqTodos(1)">Selecionar todos</button><button class="btn s o" onclick="etqTodos(0)">Limpar</button><span style="flex:1"></span><label style="margin:0;display:flex;align-items:center;gap:6px">Cópias p/ todos <input type="number" min="1" max="500" value="1" id="e-cp" style="width:64px;padding:4px 6px"></label><button class="btn s" onclick="etqCopias()">Aplicar</button></div><div class="etq-list" id="e-lista"></div></div>
<div class="card"><h3 style="margin-top:0">2. Modelo, papel e tamanho</h3><div class="gr"><div style="grid-column:span 2"><label>Modelo da etiqueta</label><select id="e-mod" onchange="ETQ.modelo=this.value;etqSalva();etqPrev()">${Object.entries(ETQ_MODELOS).map(([k,t])=>`<option value="${k}" ${k==ETQ.modelo?'selected':''}>${t}</option>`).join('')}</select></div>
<div><label>Papel</label><select id="e-pap" onchange="ETQ.papel=this.value;etqSalva();etqPrev()"><option value="rolo" ${ETQ.papel=='rolo'?'selected':''}>Rolo / impressora de etiquetas (1 por página)</option><option value="folha" ${ETQ.papel=='folha'?'selected':''}>Folha A4 (várias por página)</option></select></div>
<div><label>Tamanho</label><select id="e-tam" onchange="ETQ.tam=this.value;etqSalva();etqTam();etqPrev()">${ETQ_TAMS.map(([w,h])=>`<option value="${w}x${h}" ${ETQ.tam==w+'x'+h?'selected':''}>${w} × ${h} mm</option>`).join('')}<option value="custom" ${ETQ.tam=='custom'?'selected':''}>Personalizado...</option></select></div>
<div id="e-cus" class="${ETQ.tam=='custom'?'':'hide'}"><label>Largura (mm)</label><input type="number" id="e-w" min="15" max="300" value="${ETQ.w}" oninput="ETQ.w=this.value;etqSalva();etqPrev()"></div><div id="e-cus2" class="${ETQ.tam=='custom'?'':'hide'}"><label>Altura (mm)</label><input type="number" id="e-h" min="10" max="300" value="${ETQ.h}" oninput="ETQ.h=this.value;etqSalva();etqPrev()"></div></div>
<p class="muted" id="e-info" style="margin:10px 0"></p><div class="err" id="e-av"></div><div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center"><button class="btn" onclick="etqImprimir()">${ico('print')} Imprimir etiquetas</button><small class="muted">Na janela de impressão, deixe a escala em 100% e as margens em "Nenhuma" (rolo).</small></div></div></div>
<div class="card" style="margin-top:20px"><h3 class="noprint" style="margin-top:0">Pré-visualização <small class="muted">(tamanho real)</small></h3><div class="etq-prev"><div id="etq-sheet"></div></div></div><style id="etq-pg"></style>`;
 etqLista();etqPrev()}
function etqTam(){const c=ETQ.tam=='custom';$('#e-cus').classList.toggle('hide',!c);$('#e-cus2').classList.toggle('hide',!c)}
function etqLista(){const q=N(ETQ.q),rows=ITENS.filter(i=>N(i.codigo+' '+i.nome+' '+i.localizacao).includes(q));
 $('#e-lista').innerHTML=rows.length?rows.map(i=>`<div class="it"><input type="checkbox" ${ETQ.sel[i.id]>0?'checked':''} onchange="etqSel(${i.id},this.checked)"><div><b>${E(i.nome)}</b><br><small class="muted">${E(i.codigo)}${i.localizacao?' · '+E(i.localizacao):''}</small></div><input type="number" min="1" max="500" value="${ETQ.cop[i.id]||1}" title="Cópias" oninput="etqCop(${i.id},this.value)"></div>`).join(''):'<p style="padding:10px">Nenhum item encontrado.</p>'}
function etqSel(id,on){if(on)ETQ.sel[id]=ETQ.cop[id]||1;else delete ETQ.sel[id];etqPrev()}
function etqCop(id,v){v=Math.max(1,Math.min(500,parseInt(v)||1));ETQ.cop[id]=v;if(ETQ.sel[id]>0){ETQ.sel[id]=v;etqPrev()}}
function etqTodos(on){const q=N(ETQ.q);ITENS.filter(i=>N(i.codigo+' '+i.nome+' '+i.localizacao).includes(q)).forEach(i=>{if(on)ETQ.sel[i.id]=ETQ.cop[i.id]||1;else delete ETQ.sel[i.id]});etqLista();etqPrev()}
function etqCopias(){const v=Math.max(1,Math.min(500,parseInt($('#e-cp').value)||1));ITENS.forEach(i=>{ETQ.cop[i.id]=v;if(ETQ.sel[i.id]>0)ETQ.sel[i.id]=v});etqLista();etqPrev()}
const ETQ_MAX=2000;
function etqPrev(){const [W,H]=etqDim(),lista=etqItens(),tot=lista.reduce((a,x)=>a+x.n,0),folha=ETQ.papel=='folha';
 $('#e-n').textContent=lista.length;$('#e-t').textContent=tot;
 let info='Etiqueta de '+W+' × '+H+' mm',av='';
 if(folha){const cols=Math.max(1,Math.floor((194+2)/(W+2))),rows=Math.max(1,Math.floor((281+2)/(H+2)));info+=` · cabem ${cols*rows} por folha A4 (${cols} × ${rows})`+((W>194||H>281)?' — maior que a folha, será cortada':'')}
 else info+=' · uma etiqueta por página, no tamanho exato do papel';
 if(lista.length){const b=code128svg(lista[0].it.codigo),pad=Math.max(1,Math.min(W,H)*0.06),mm=(W-2*pad)/b.modulos;if(mm<0.19)av=`⚠ Neste tamanho as barras ficam muito finas (${mm.toFixed(2)} mm) e o leitor pode falhar. Use uma etiqueta maior ou um código mais curto.`}
 if(tot>ETQ_MAX)av=`Máximo de ${ETQ_MAX} etiquetas por impressão (você escolheu ${tot}).`;
 $('#e-info').textContent=info;$('#e-av').textContent=av;
 const sh=$('#etq-sheet');sh.style.cssText=folha?`display:grid;grid-template-columns:repeat(auto-fill,${W}mm);gap:2mm;justify-content:start`:'';
 $('#etq-pg').textContent=folha?'@page{size:A4;margin:8mm}':`@page{size:${W}mm ${H}mm;margin:0}`;
 document.body.classList.toggle('etq-folha',folha);document.body.classList.toggle('etq-rolo',!folha);
 sh.innerHTML=tot&&tot<=ETQ_MAX?lista.map(x=>Array(x.n).fill(etqHtml(x.it,W,H,ETQ.modelo)).join('')).join(''):'<p class="muted" style="padding:10px">Selecione ao menos um item para ver as etiquetas.</p>'}
function etqImprimir(){if(!etqItens().length)return $('#e-av').textContent='Selecione ao menos um item.';if(etqItens().reduce((a,x)=>a+x.n,0)>ETQ_MAX)return;window.print()}
function etqItem(id){ETQ.sel={};ETQ.sel[id]=ETQ.cop[id]||1;fecharPopup();go('etq')}

let CFG=null;
const CAMPOS={atual_minimo:'Quantidade atual e estoque mínimo',localizacao:'Localização do item',ultima_compra:'Última compra (data, quantidade, valor, fornecedor)',consumido:'Consumido desde a última compra',consumo_mensal:'Consumo médio mensal',calculo:'Cálculo da estimativa, passo a passo',sugestao:'Estimativa de compra',valor:'Valor aproximado da compra'};
async function backup(){bkDraw(await api('backup'))}
function bkDraw(j){const kb=n=>(n/1024).toFixed(0)+' KB';
$('#m').innerHTML=hero('Backup','Copie o banco de dados agora, antes de mudanças grandes')+
`<div class="card"><button class="btn" id="bkb" onclick="bkFazer()">Fazer backup agora</button><div class="err" id="fe"></div><div class="okm" id="fo"></div><small class="muted">A cópia fica na pasta <b>backup</b> do servidor, com a data e a hora no nome.</small></div>
<div class="card"><h3>Últimos backups</h3>${j.arquivos.length?'<table><thead><tr><th>Arquivo</th><th>Data</th><th class="num">Tamanho</th></tr></thead><tbody>'+j.arquivos.map(a=>`<tr><td>${E(a.nome)}</td><td>${a.quando}</td><td class="num">${kb(a.tamanho)}</td></tr>`).join('')+'</tbody></table>':'<p class="muted">Nenhum backup encontrado na pasta.</p>'}</div>`}
async function bkFazer(){$('#fe').textContent='';$('#fo').textContent='';$('#bkb').disabled=true;try{const r=await api('backup','POST');const j=await api('backup');bkDraw(j);$('#fo').textContent='Backup criado: '+r.arquivo}catch(e){$('#fe').textContent=e.message;$('#bkb').disabled=false}}
async function modelos(){CFG=await api('modelos');modDraw()}
function modCols(k){return CFG[k].cols.map((c,i)=>`<div style="display:flex;gap:8px;align-items:center;margin:5px 0"><input type="checkbox" ${c.ativo?'checked':''} onchange="CFG.${k}.cols[${i}].ativo=this.checked" style="width:auto"><input value="${E(c.titulo)}" oninput="CFG.${k}.cols[${i}].titulo=this.value"><button class="btn s o" onclick="modMove('${k}',${i},-1)">↑</button><button class="btn s o" onclick="modMove('${k}',${i},1)">↓</button></div>`).join('')}
function modMove(k,i,d){const a=CFG[k].cols,j=i+d;if(j<0||j>=a.length)return;[a[i],a[j]]=[a[j],a[i]];modDraw()}
const opt=(v,a,t)=>`<option value="${v}" ${v==a?'selected':''}>${t}</option>`;
const modOpt=k=>`<div class="gr" style="margin-bottom:10px"><div><label>Separador de colunas</label><select onchange="CFG.${k}.sep=this.value">${opt(';',CFG[k].sep,'Ponto e vírgula ( ; ) – Excel em português')}${opt(',',CFG[k].sep,'Vírgula ( , )')}${opt('\t',CFG[k].sep,'Tabulação')}</select></div>
<div><label>Decimais</label><select onchange="CFG.${k}.decimal=this.value">${opt(',',CFG[k].decimal,'Vírgula (1234,56)')}${opt('.',CFG[k].decimal,'Ponto (1234.56)')}</select></div>
<div><label>Datas</label><select onchange="CFG.${k}.data=this.value">${opt('br',CFG[k].data,'31/12/2026')}${opt('iso',CFG[k].data,'2026-12-31')}</select></div>
<label class="ck" style="margin-top:22px"><input type="checkbox" ${CFG[k].bom?'checked':''} onchange="CFG.${k}.bom=this.checked"> Acentos corretos no Excel</label></div>`;
function modDraw(){const p=CFG.pdf,cs=p.campos;
$('#m').innerHTML=hero('Modelos','Personalize o PDF de reposição e as planilhas CSV com a cara da empresa')+
`<div class="card"><h3>PDF de reposição</h3><div class="gr"><div><label>Nome da empresa</label><input value="${E(p.empresa)}" oninput="CFG.pdf.empresa=this.value" placeholder="Ex.: Minha Empresa Ltda"></div><div><label>Título do relatório</label><input value="${E(p.titulo)}" oninput="CFG.pdf.titulo=this.value"></div>
<div style="grid-column:span 2"><label>Linha de apresentação (CNPJ, endereço, telefone...)</label><input value="${E(p.subtitulo)}" oninput="CFG.pdf.subtitulo=this.value"></div><div><label>Cor de destaque</label><input type="color" value="${p.cor}" oninput="CFG.pdf.cor=this.value" style="padding:2px;height:40px"></div></div>
<div style="margin:14px 0"><label>Logo da empresa (aparece sobre fundo branco)</label>${p.logo?`<img src="${API}modelos/logo?t=${Date.now()}" style="max-height:60px;border:1px solid var(--l);border-radius:8px;padding:4px;margin-bottom:6px"> <button class="btn s o" onclick="logoDel()">Remover logo</button><br>`:''}<input type="file" accept="image/png,image/jpeg,image/gif,image/webp" onchange="logoUp(this)"><small class="muted">Qualquer tamanho: o sistema reduz e ajusta a imagem automaticamente.</small></div>
<label>Informações de cada item</label><div class="gr w3" style="margin-bottom:10px">${Object.entries(CAMPOS).map(([k,t])=>`<label class="ck"><input type="checkbox" ${cs[k]?'checked':''} onchange="CFG.pdf.campos.${k}=this.checked"> ${t}</label>`).join('')}</div>
<div class="gr w3"><label class="ck"><input type="checkbox" ${p.nota_formula?'checked':''} onchange="CFG.pdf.nota_formula=this.checked"> Nota explicando o cálculo no rodapé</label><label class="ck"><input type="checkbox" ${p.assinaturas?'checked':''} onchange="CFG.pdf.assinaturas=this.checked"> Campos de assinatura (solicitante e aprovador)</label></div>
<div style="margin-top:10px"><label>Texto do rodapé</label><input value="${E(p.rodape)}" oninput="CFG.pdf.rodape=this.value" placeholder="Ex.: Documento interno – Departamento de Compras"></div></div>
<div class="gr2"><div class="card"><h3>CSV – Movimentações</h3>${modOpt('csv_mov')}<label>Colunas (marque, renomeie e reordene)</label>${modCols('csv_mov')}</div><div class="card"><h3>CSV – Estoque</h3>${modOpt('csv_itens')}<label>Colunas (marque, renomeie e reordene)</label>${modCols('csv_itens')}</div></div>
<div class="card"><button class="btn" onclick="modSalvar()">Salvar modelos</button> <a class="btn o" target="_blank" href="${API}reposicao.pdf?demo=1">Pré-visualizar PDF (dados de exemplo)</a><div class="err" id="fe"></div><div class="okm" id="fo"></div><small class="muted">Salve antes de pré-visualizar. As alterações valem para todos os usuários.</small></div>`}
function reduzLogo(f){return new Promise((ok,err)=>{const u=URL.createObjectURL(f),im=new Image();im.onload=()=>{URL.revokeObjectURL(u);if(!im.naturalWidth||!im.naturalHeight)return err(new Error('a imagem não tem tamanho definido'));
 const k=Math.min(1,800/im.naturalWidth,400/im.naturalHeight),c=document.createElement('canvas');c.width=Math.max(1,Math.round(im.naturalWidth*k));c.height=Math.max(1,Math.round(im.naturalHeight*k));c.getContext('2d').drawImage(im,0,0,c.width,c.height);c.toBlob(b=>b?ok(b):err(new Error('falha ao converter a imagem')),'image/png')};
 im.onerror=()=>err(new Error('o arquivo não é uma imagem válida (use PNG, JPG, GIF ou WEBP)'));im.src=u})}
async function logoUp(el){const f=el.files[0];if(!f)return;$('#fe').textContent=$('#fo').textContent='';
 try{const blob=await reduzLogo(f),r=await fetch(API+'modelos/logo?nome=logo.png',{method:'POST',body:blob}),j=await r.json();if(!r.ok)throw new Error(j.erro||'erro ao enviar');CFG.pdf.logo=j.logo;modDraw();$('#fo').textContent='Logo enviada. Clique em "Salvar modelos" para guardar os demais ajustes.'}
 catch(e){$('#fe').textContent='Não foi possível usar essa imagem: '+e.message}el.value=''}
async function logoDel(){await api('modelos/logo','DELETE');CFG.pdf.logo='';modDraw()}
async function modSalvar(){try{await api('modelos','PUT',{pdf:CFG.pdf,csv_mov:CFG.csv_mov,csv_itens:CFG.csv_itens});await modelos();$('#fo').textContent='Modelos salvos.'}catch(e){$('#fe').textContent=e.message}}
/* ---------- Cadastros ---------- */
function catChg(){$('#c-vd-w').classList.toggle('hide',$('#c-cat').value!='consumivel')}
async function cad(){await carregar();const r=EDIT?ITENS.find(i=>i.id==EDIT):{codigo:'',nome:'',unidade:'un',minimo:0,localizacao:'',categoria:'',grupo:'',validade_dias:0};if(!EDIT)r.codigo=(await api('proximo-codigo')).codigo;
$('#m').innerHTML=hero('Cadastros','Itens do almoxarifado'+(ADM?' e setores':''))+`<div class="card"><h3>${EDIT?'Editar item':'Novo item'}</h3><div class="gr"><div><label>Código / código de barras</label><input id="c-cod" value="${E(r.codigo)}">${EDIT?'':'<small>Gerado automaticamente. Apague e digite o código do fabricante, se preferir (vazio = automático).</small>'}</div><div style="grid-column:span 2"><label>Nome</label><input id="c-nome" value="${E(r.nome)}"></div>
<div><label>Unidade</label>${selNovo('c-un',UNIDS,r.unidade,'Selecione...')}</div><div><label>Estoque mínimo</label><input type="number" step="any" min="0" id="c-min" value="${E(r.minimo)}"></div><div><label>Localização</label>${selNovo('c-loc',LOCAIS,r.localizacao,'Sem localização')}</div>
<div><label>Grupo</label>${selNovo('c-grupo',GRUPOS,r.grupo,'Sem grupo')}</div><div><label>Categoria</label><select id="c-cat" onchange="catChg()"><option value="">Material / outros (sem validade)</option><option value="consumivel" ${r.categoria=='consumivel'?'selected':''}>Consumível (tem validade)</option></select></div><div id="c-vd-w" class="${r.categoria=='consumivel'?'':'hide'}"><label>Validade (dias)</label><input type="number" min="1" step="1" id="c-vd" value="${r.validade_dias||''}" placeholder="Ex.: 180"><small class="muted">Usado para calcular a data de validade de cada entrada.</small></div></div>
<div class="err" id="fe"></div><button class="btn" onclick="salvarItem()">Salvar</button> ${EDIT?'<button class="btn o" onclick="EDIT=null;cad()">Cancelar</button>':''}</div>
<div class="card tw"><table><tr><th>Código</th><th>Nome</th><th>Un.</th><th>Grupo</th><th>Categoria</th><th class="num">Mínimo</th><th>Local</th><th></th></tr>${ITENS.map(i=>`<tr><td>${E(i.codigo)}</td><td>${E(i.nome)}</td><td>${E(i.unidade)}</td><td>${E(i.grupo)}</td><td>${i.categoria=='consumivel'?'Consumível · '+i.validade_dias+' d':'Outros'}</td><td class="num">${Q(i.minimo)}</td><td>${E(i.localizacao)}</td><td class="num" style="white-space:nowrap"><button class="btn s o" onclick="EDIT=${i.id};cad();scrollTo(0,0)">Editar</button> ${ADM?`<button class="btn s o" onclick="delItem(${i.id})">Excluir</button>`:''}</td></tr>`).join('')}</table></div>
${ADM?`<div class="card"><h3>Setores</h3><div class="bar"><input id="c-set" placeholder="Novo setor" onkeydown="if(event.key=='Enter')addSet()"><button class="btn" onclick="addSet()">Adicionar</button></div>${SETORES.map(s=>`<div style="padding:6px 0;border-bottom:1px solid var(--l)">${E(s)} <button class="btn s o" style="float:right" onclick="delSet('${encodeURIComponent(s)}')">Excluir</button></div>`).join('')}</div>`:''}`}
async function salvarItem(){try{await api('itens'+(EDIT?'/'+EDIT:''),EDIT?'PUT':'POST',{codigo:$('#c-cod').value,nome:$('#c-nome').value,unidade:vSel('c-un')||'un',minimo:$('#c-min').value,localizacao:vSel('c-loc'),categoria:$('#c-cat').value,grupo:vSel('c-grupo'),validade_dias:$('#c-vd').value});EDIT=null;cad()}catch(e){$('#fe').textContent=e.message}}
async function delItem(i){if(confirm('Excluir este item?')){try{await api('itens/'+i,'DELETE');cad()}catch(e){alert(e.message)}}}
async function addSet(){try{await api('setores','POST',{nome:$('#c-set').value});cad()}catch(e){alert(e.message)}}
async function delSet(n){if(confirm('Excluir o setor?')){try{await api('setores/'+n,'DELETE');cad()}catch(e){alert(e.message)}}}
new MutationObserver(()=>document.querySelectorAll('input:not([autocomplete]),textarea:not([autocomplete])').forEach(e=>e.setAttribute('autocomplete','off'))).observe(document.body,{childList:true,subtree:true});
boot()""" + '</script></body></html>')
