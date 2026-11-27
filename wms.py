#!/usr/bin/env python3
"""NexLog Estoque (WMS) - módulo do NexLog Hub. Não roda sozinho: execute  python nexlog.py"""
import copy, csv, io, json, os, math, re, secrets, sqlite3, struct, zlib
from datetime import date, timedelta
from urllib.parse import urlparse, parse_qs, unquote, quote
from tema import CSS
import seguranca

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
    if not c.execute("SELECT 1 FROM wms_setores").fetchone():
        c.executemany("INSERT INTO wms_setores(nome) VALUES(?)", [(s,) for s in SETORES_INICIAIS])
    os.makedirs(ANEXOS, exist_ok=True)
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
    sql = """SELECT i.id,i.codigo,i.nome,i.unidade,i.minimo,i.localizacao,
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
    """Painel só com quantidades (sem valores em R$)."""
    its = itens(c)
    por_setor = [dict(r) for r in c.execute(
        "SELECT setor, COUNT(*) AS n, COUNT(DISTINCT item_id) AS itens FROM wms_mov WHERE tipo='saida' AND data BETWEEN ? AND ? "
        "GROUP BY setor ORDER BY n DESC, setor", (de, ate))]
    por_item = [dict(r) for r in c.execute(
        "SELECT i.nome, i.unidade, SUM(m.qtd) AS qtd, COUNT(*) AS n FROM wms_mov m JOIN wms_itens i ON i.id=m.item_id "
        "WHERE m.tipo='saida' AND m.data BETWEEN ? AND ? GROUP BY i.id ORDER BY n DESC, qtd DESC LIMIT 10", (de, ate))]
    ini = (date.today().replace(day=1) - timedelta(days=150)).replace(day=1).isoformat()
    mensal = [dict(r) for r in c.execute(
        "SELECT substr(data,1,7) AS mes, SUM(tipo='entrada') AS entradas, SUM(tipo='saida') AS saidas FROM wms_mov WHERE data>=? GROUP BY mes ORDER BY mes", (ini,))]
    n_saidas = c.execute("SELECT COUNT(*) FROM wms_mov WHERE tipo='saida' AND data BETWEEN ? AND ?", (de, ate)).fetchone()[0]
    return {"n_itens": len(its), "n_abaixo": sum(1 for i in its if i["abaixo"]), "n_saidas": n_saidas,
            "por_setor": por_setor, "por_item": por_item, "mensal": mensal}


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
    cons = c.execute("SELECT COALESCE(SUM(qtd),0) FROM wms_mov WHERE item_id=? AND tipo='saida' AND data>?",
                     (iid, (hj - timedelta(days=janela)).isoformat())).fetchone()[0]
    return cons / (janela / 30)


def reposicao(c, meses):
    hj = date.today(); res = []
    for it in itens(c):
        if not it["abaixo"]: continue
        ul = c.execute("SELECT * FROM wms_mov WHERE item_id=? AND tipo='entrada' ORDER BY data DESC,id DESC LIMIT 1", (it["id"],)).fetchone()
        taxa = taxa_mensal(c, it["id"], hj); cons = dias = None
        if ul:
            cons = c.execute("SELECT COALESCE(SUM(qtd),0) FROM wms_mov WHERE item_id=? AND tipo='saida' AND (data>? OR (data=? AND id>?))",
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
    for tentativa in range(3):
        if not cod: cod = proximo_codigo(c)
        try:
            if i is None: i = c.execute("INSERT INTO wms_itens(codigo,nome,unidade,minimo,localizacao) VALUES(?,?,?,?,?)", (cod, nome, un, mn, loc)).lastrowid
            else: c.execute("UPDATE wms_itens SET codigo=?,nome=?,unidade=?,minimo=?,localizacao=? WHERE id=?", (cod, nome, un, mn, loc, i))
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
    else:
        if round(qtd, 4) > it["saldo"]: raise ValueError(f"Saldo insuficiente: há {fq(it['saldo'])} {it['unidade']} em estoque")
        setor = (d.get("setor") or "").strip()
        if not c.execute("SELECT 1 FROM wms_setores WHERE nome=?", (setor,)).fetchone(): raise ValueError("Selecione o setor de destino")
        vu = it["custo"]  # saída valorizada pelo custo médio das compras
    mid = c.execute("INSERT INTO wms_mov(item_id,tipo,data,qtd,valor_unit,validade,setor,motivo,nf,fornecedor,usuario,criado_em) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))",
                    (it["id"], tipo, data, qtd, vu, val, setor, (d.get("motivo") or "").strip(), (d.get("nf") or "").strip(),
                     (d.get("fornecedor") or "").strip(), u["nome"])).lastrowid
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
           ("fornecedor", "Fornecedor", "t", lambda r: r["fornecedor"]), ("usuario", "Usuário", "t", lambda r: r["usuario"])]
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
    if m == "GET" and sub == "/api/itens":
        return h.send({"itens": itens(c), "setores": [r[0] for r in c.execute("SELECT nome FROM wms_setores ORDER BY nome")],
                       "fornecedores": [r[0] for r in c.execute("SELECT DISTINCT fornecedor FROM wms_mov WHERE fornecedor<>'' ORDER BY fornecedor")],
                       "locais": [r[0] for r in c.execute("SELECT DISTINCT localizacao FROM wms_itens WHERE localizacao<>'' ORDER BY localizacao")]})
    if m == "GET" and sub == "/api/proximo-codigo": return h.send({"codigo": proximo_codigo(c)})
    if sub == "/api/itens" and m == "POST": return h.send({"ok": 1, "id": salvar_item(c, h.body(), None)})
    if sub.startswith("/api/itens/"):
        i = int(sub.split("/")[-1])
        if m == "PUT": salvar_item(c, h.body(), i); return h.send({"ok": 1})
        if m == "DELETE":
            if not adm: return h.send({"erro": "Somente o administrador exclui itens"}, 403)
            if c.execute("SELECT 1 FROM wms_mov WHERE item_id=?", (i,)).fetchone(): return h.send({"erro": "O item tem movimentações e não pode ser excluído"}, 400)
            c.execute("DELETE FROM wms_itens WHERE id=?", (i,)); c.commit(); return h.send({"ok": 1})
    if sub in ("/api/setores", ) or sub.startswith("/api/setores/"):
        if not adm: return h.send({"erro": "Somente o administrador gerencia setores"}, 403)
        if m == "POST":
            nome = (h.body().get("nome") or "").strip()
            if not nome: return h.send({"erro": "Informe o nome"}, 400)
            try: c.execute("INSERT INTO wms_setores(nome) VALUES(?)", (nome,))
            except sqlite3.IntegrityError: return h.send({"erro": "Esse setor já existe"}, 400)
            c.commit(); return h.send({"ok": 1})
        if m == "DELETE":
            nome = unquote(sub.split("/")[-1])
            if c.execute("SELECT 1 FROM wms_mov WHERE setor=?", (nome,)).fetchone(): return h.send({"erro": "Setor em uso por movimentações; não pode ser excluído"}, 400)
            c.execute("DELETE FROM wms_setores WHERE nome=?", (nome,)); c.commit(); return h.send({"ok": 1})
    if sub == "/api/mov" and m == "GET":
        rows = buscar_mov(c, q, 1000); nt = {}
        for n in c.execute("SELECT id,mov_id,nome FROM wms_notas ORDER BY id"): nt.setdefault(n["mov_id"], []).append({"id": n["id"], "nome": n["nome"]})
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
        return h.send({"ok": 1, "id": mid, "saldo": saldo, "nome": it["nome"], "unidade": it["unidade"], "codigo_novo": it["codigo"] if novo else ""})
    if sub.startswith("/api/mov/") and m == "DELETE":
        if not adm: return h.send({"erro": "Somente o administrador exclui movimentações"}, 403)
        apagar_mov(c, int(sub.split("/")[-1])); return h.send({"ok": 1})
    if sub.startswith("/api/anexo/"):
        i = int(sub.split("/")[-1])
        if m == "POST":
            mv = c.execute("SELECT tipo FROM wms_mov WHERE id=?", (i,)).fetchone()
            if not mv or mv["tipo"] != "entrada": return h.send({"erro": "A nota fiscal só pode ser anexada a uma entrada"}, 400)
            nome = os.path.basename(unquote(q.get("nome", "nota")))[-150:]
            ext = os.path.splitext(nome)[1].lower()
            if ext not in EXT_OK: return h.send({"erro": "Formato não permitido (use PDF, XML, PNG ou JPG)"}, 400)
            dados = seguranca.ler_upload(h)
            if not seguranca.anexo_ok(ext, dados): return h.send({"erro": "O conteúdo do arquivo não corresponde ao formato informado"}, 400)
            arq = f"{i}_{secrets.token_hex(4)}_" + "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in nome)
            with open(os.path.join(ANEXOS, arq), "wb") as fh: fh.write(dados)
            c.execute("INSERT INTO wms_notas(mov_id,nome,arquivo,enviado_por,enviado_em) VALUES(?,?,?,?,datetime('now','localtime'))", (i, nome, arq, u["nome"]))
            c.commit(); return h.send({"ok": 1})
        r = c.execute("SELECT * FROM wms_notas WHERE id=?", (i,)).fetchone()
        if not r: return h.send({"erro": "Arquivo não encontrado"}, 404)
        if m == "DELETE":
            if not adm: return h.send({"erro": "Somente o administrador remove arquivos"}, 403)
            try: os.remove(os.path.join(ANEXOS, r["arquivo"]))
            except OSError: pass
            c.execute("DELETE FROM wms_notas WHERE id=?", (i,)); c.commit(); return h.send({"ok": 1})
        ct, cab = seguranca.cabecalhos_download(os.path.splitext(r["arquivo"])[1], r["nome"], quote)
        with open(os.path.join(ANEXOS, os.path.basename(r["arquivo"])), "rb") as fh:
            return h.send(fh.read(), ctype=ct, extra=cab)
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
            return h.send({"ok": 1})
    if sub == "/api/export/mov.csv": return csv_gerar(h, c, "csv_mov", "movimentacoes.csv", list(reversed(buscar_mov(c, q))))
    if sub == "/api/export/itens.csv": return csv_gerar(h, c, "csv_itens", "estoque.csv", itens(c))
    return h.send({"erro": "Não encontrado"}, 404)


# ---------- interface ----------
PAGE = ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>NexLog Estoque</title><style>' + CSS + '</style></head><body><div id="app"></div><script>' + r"""
const $=s=>document.querySelector(s),API='/estoque/api/';
const E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const N=s=>String(s??'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
const R=v=>(+v||0).toLocaleString('pt-BR',{style:'currency',currency:'BRL'}),Q=v=>(+v||0).toLocaleString('pt-BR',{maximumFractionDigits:3}),D=s=>s?s.split('-').reverse().join('/'):'';
let ME,ITENS=[],SETORES=[],TIPO='entrada',EDIT=null,ADM=false,MOVS=[],FORN=[],LOCAIS=[],UNIDS=[];
const UNID=['un','cx','pç','kg','g','L','ml','m','rolo','pct','par','kit','saco','fardo'];
async function api(p,m='GET',b){const r=await fetch(API+p,{method:m,headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
 if(r.status==401){location='/';throw new Error('Sessão expirada')}const j=await r.json();if(!r.ok)throw new Error(j.erro||'Erro');return j}
const hero=(t,s,ks='')=>`<div class="hero"><div><h1>${t}</h1><p>${s}</p></div>${ks}</div>`;
const kp=(t,v,cor='')=>`<div class="k">${t}<br><b${cor?` style="color:${cor}"`:''}>${v}</b></div>`;
async function boot(){const r=await fetch('/api/me');if(!r.ok){location='/';return}ME=await r.json();ADM=(ME.apps.find(a=>a.id=='estoque')||{}).papel=='admin';
 $('#app').innerHTML=`<div class="top">NexLog — Controle de estoque</div><div class="nav"><img src="/logo.png" class="logo" alt="" onerror="this.style.display='none'"><a class="btn" href="/">Hub</a>${[['painel','Painel'],['estoque','Estoque'],['mov','Movimentar'],['hist','Histórico'],['repo','Reposição'],['cad','Cadastros']].concat(ADM?[['modelos','Modelos']]:[]).map(([k,t])=>`<button class="btn" id="n-${k}" onclick="go('${k}')">${t}</button>`).join('')}
 <span class="sp"></span><span>${E(ME.nome)}</span><button class="btn" onclick="sair()">Sair</button></div><main id="m"></main>`;go('painel')}
async function sair(){await fetch('/api/logout',{method:'POST'});location='/'}
async function carregar(){const j=await api('itens');ITENS=j.itens;SETORES=j.setores;FORN=j.fornecedores;LOCAIS=j.locais;UNIDS=[...new Set([...UNID,...ITENS.map(i=>i.unidade)])]}
function selNovo(id,lista,val,ph){const l=[...new Set([...lista,...(val&&!lista.includes(val)?[val]:[])])];return `<select id="${id}" onchange="novoSel('${id}')"><option value="">${ph}</option>${l.map(x=>`<option ${x==val?'selected':''}>${E(x)}</option>`).join('')}<option value="__novo">+ Novo...</option></select><input id="${id}-n" class="hide" placeholder="Digite o novo valor" style="margin-top:6px">`}
function novoSel(id){const n=$('#'+id).value=='__novo';$('#'+id+'-n').classList.toggle('hide',!n);if(n)$('#'+id+'-n').focus()}
const vSel=id=>$('#'+id).value=='__novo'?$('#'+id+'-n').value.trim():$('#'+id).value;
function go(v){document.querySelectorAll('.nav button.btn').forEach(a=>a.classList.toggle('on',a.id=='n-'+v));({painel,estoque,mov,hist,repo,cad,modelos})[v]().catch(e=>$('#m').innerHTML=`<p class="err">${E(e.message)}</p>`)}
const bars=(a,lab,fmt,key,cls='')=>{const mx=Math.max(...a.map(x=>x[key]||0),1);return a.length?a.map(x=>`<div class="br"><span title="${E(x[lab])}">${E(x[lab]||'—')}</span><div class="bb ${cls}"><i style="width:${(x[key]||0)/mx*100}%"></i></div><b>${fmt(x)}</b></div>`).join(''):'<p class="muted">Sem dados no período.</p>'};
async function painel(){const hj=new Date().toISOString().slice(0,10),de=$('#de')?.value||hj.slice(0,8)+'01',ate=$('#ate')?.value||hj;const j=await api(`dashboard?de=${de}&ate=${ate}`);
const mx=Math.max(...j.mensal.map(x=>Math.max(x.entradas,x.saidas)),1),mr=(l,v,cls,t)=>`<div class="br"><span>${l}</span><div class="bb ${cls}"><i style="width:${v/mx*100}%"></i></div><b>${t}</b></div>`;
$('#m').innerHTML=hero('Painel','Quantidade de saídas por setor e por item',kp('Itens cadastrados',j.n_itens)+kp('Abaixo do mínimo',j.n_abaixo,j.n_abaixo?'#c0392b':'')+kp('Saídas no período',j.n_saidas))+
`<div class="card"><div class="bar"><div><label>De</label><input type="date" id="de" value="${de}"></div><div><label>Até</label><input type="date" id="ate" value="${ate}"></div><button class="btn" onclick="painel()">Atualizar</button></div></div>
<div class="gr2"><div class="card"><h3>Saídas por setor</h3>${bars(j.por_setor,'setor',x=>x.n+' saída(s) · '+x.itens+' item(ns)','n')}</div>
<div class="card"><h3>Itens com mais saída</h3>${bars(j.por_item,'nome',x=>Q(x.qtd)+' '+E(x.unidade)+' · '+x.n+'x','n')}</div></div>
<div class="card"><h3>Entradas × saídas por mês (nº de lançamentos)</h3>${j.mensal.length?j.mensal.map(x=>`<div style="margin:10px 0">${mr(x.mes.split('-').reverse().join('/'),x.entradas,'e',x.entradas+' entrada(s)')}${mr('',x.saidas,'',x.saidas+' saída(s)')}</div>`).join('')+'<small class="muted">Cinza = entradas · Verde = saídas</small>':'<p class="muted">Sem movimentações.</p>'}</div>`}
async function estoque(){await carregar();const baixo=ITENS.filter(i=>i.abaixo).length;
$('#m').innerHTML=hero('Estoque','Saldo, custo médio e valor de cada item',kp('Itens',ITENS.length)+kp('Abaixo do mínimo',baixo,baixo?'#c0392b':''))+`<div class="card"><div class="bar"><input id="q" placeholder="Buscar item, código ou local..." oninput="tabItens()"><label class="ck"><input type="checkbox" id="so" onchange="tabItens()"> só abaixo do mínimo</label><a class="btn o" href="${API}export/itens.csv">Exportar CSV</a></div><div class="tw" id="tb"></div></div>`;tabItens()}
function tabItens(){const q=N($('#q').value),so=$('#so').checked,rows=ITENS.filter(i=>N(i.codigo+' '+i.nome+' '+i.localizacao).includes(q)&&(!so||i.abaixo));
$('#tb').innerHTML=rows.length?`<table><tr><th>Código</th><th>Item</th><th>Local</th><th class="num">Saldo</th><th class="num">Mínimo</th><th class="num">Custo médio</th><th class="num">Valor</th><th></th></tr>${rows.map(i=>`<tr><td>${E(i.codigo)}</td><td>${E(i.nome)}</td><td>${E(i.localizacao)}</td><td class="num"><b>${Q(i.saldo)}</b> ${E(i.unidade)}</td><td class="num">${Q(i.minimo)}</td><td class="num">${R(i.custo)}</td><td class="num">${R(i.valor_estoque)}</td><td><span class="tag ${i.abaixo?'r':'ok'}">${i.abaixo?'Abaixo do mínimo':'OK'}</span></td></tr>`).join('')}</table>`:'<p>Nenhum item encontrado.</p>'}
async function mov(){await carregar();const hj=new Date().toISOString().slice(0,10);
$('#m').innerHTML=hero('Movimentar','Entradas (compras) e saídas (consumo por setor)')+`<div class="seg"><button id="t-entrada" onclick="setTipo('entrada')">Entrada</button><button id="t-saida" onclick="setTipo('saida')">Saída</button></div>
<div class="card"><div class="gr"><div style="grid-column:span 2"><label>Item</label><input id="f-busca" placeholder="Filtrar por nome ou código (ou leia o código de barras e tecle Enter)" oninput="montaItens()" onkeydown="buscaKey(event)" style="margin-bottom:6px"><select id="f-item" onchange="infoItem()"></select><small id="info"></small></div>
<div><label>Data</label><input type="date" id="f-data" value="${hj}"></div><div><label>Quantidade</label><input type="number" step="any" min="0" id="f-qtd"></div>
<div class="e"><label>Valor unitário (R$)</label><input type="number" step="0.01" min="0" id="f-vu"></div><div class="e"><label>Validade</label><input type="date" id="f-val"></div><div class="e"><label>Nº da nota fiscal</label><input id="f-nf"></div><div class="e"><label>Fornecedor</label>${selNovo('f-forn',FORN,'','Selecione...')}</div>
<div class="s"><label>Setor de destino</label><select id="f-setor"><option value="">Selecione...</option>${SETORES.map(s=>`<option>${E(s)}</option>`).join('')}</select></div><div class="s" style="grid-column:span 2"><label>Motivo / observação</label><input id="f-motivo"></div></div>
<div id="novo" class="hide" style="margin-top:16px;padding-top:14px;border-top:1px solid var(--l)"><h3 style="margin-top:0">Novo item — primeira entrada</h3><div class="gr"><div><label>Código</label><input id="n-cod"><small>Gerado automaticamente. Apague e digite o código do fabricante, se preferir.</small></div><div style="grid-column:span 2"><label>Nome do item</label><input id="n-nome"></div>
<div><label>Unidade</label>${selNovo('n-un',UNIDS,'un','Selecione...')}</div><div><label>Estoque mínimo</label><input type="number" step="any" min="0" id="n-min" value="0"></div><div><label>Localização</label>${selNovo('n-loc',LOCAIS,'','Sem localização')}</div></div></div>
<div class="e" style="margin:14px 0"><label>Notas fiscais (PDF, XML, PNG, JPG - até 20 MB cada)</label><input type="file" id="f-files" multiple accept=".pdf,.xml,.png,.jpg,.jpeg"></div>
<div style="margin-top:14px"><button class="btn" onclick="salvarMov()">Registrar</button></div><div class="err" id="fe"></div><div class="okm" id="fo"></div></div>`;setTipo(TIPO)}
function setTipo(t){TIPO=t;['entrada','saida'].forEach(x=>$('#t-'+x).classList.toggle('on',x==t));document.querySelectorAll('.e').forEach(e=>e.classList.toggle('hide',t!='entrada'));document.querySelectorAll('.s').forEach(e=>e.classList.toggle('hide',t!='saida'));montaItens()}
function montaItens(){const q=N($('#f-busca').value),atual=$('#f-item').value,l=ITENS.filter(i=>!q||N(i.codigo+' '+i.nome).includes(q));
$('#f-item').innerHTML=`<option value="">${l.length?'Selecione o item...':'Nenhum item encontrado'}</option>${TIPO=='entrada'?'<option value="__novo">+ Novo item (primeira entrada)</option>':''}${l.map(i=>`<option value="${i.id}">${E(i.codigo)} — ${E(i.nome)}</option>`).join('')}`;
if([...$('#f-item').options].some(o=>o.value==atual))$('#f-item').value=atual;infoItem()}
function buscaKey(e){if(e.key!='Enter')return;e.preventDefault();const v=N($('#f-busca').value),l=ITENS.filter(i=>N(i.codigo+' '+i.nome).includes(v)),i=ITENS.find(x=>N(x.codigo)==v)||(l.length==1?l[0]:null);if(i){$('#f-item').value=i.id;infoItem();$('#f-qtd').focus()}}
function infoItem(){const v=$('#f-item').value,i=ITENS.find(x=>x.id==v);$('#novo').classList.toggle('hide',v!='__novo'||TIPO!='entrada');
if(v=='__novo'&&!$('#n-cod').value)api('proximo-codigo').then(j=>{if(!$('#n-cod').value)$('#n-cod').value=j.codigo});
$('#info').textContent=i?`Saldo atual: ${Q(i.saldo)} ${i.unidade}${i.localizacao?' · Local: '+i.localizacao:''}`:''}
async function salvarMov(){$('#fe').textContent=$('#fo').textContent='';const v=$('#f-item').value;if(!v)return $('#fe').textContent='Selecione o item';
const b={tipo:TIPO,data:$('#f-data').value,qtd:$('#f-qtd').value,valor_unit:$('#f-vu').value,validade:$('#f-val').value,nf:$('#f-nf').value,fornecedor:vSel('f-forn'),setor:$('#f-setor').value,motivo:$('#f-motivo').value};
if(v=='__novo')b.novo_item={codigo:$('#n-cod').value.trim(),nome:$('#n-nome').value,unidade:vSel('n-un')||'un',minimo:$('#n-min').value,localizacao:vSel('n-loc')};else b.item_id=+v;
try{const j=await api('mov','POST',b);let falhas=0;if(TIPO=='entrada')for(const f of $('#f-files').files){const r=await fetch(API+'anexo/'+j.id+'?nome='+encodeURIComponent(f.name),{method:'POST',body:f});if(!r.ok)falhas++}
 await mov();$('#fo').textContent=(j.codigo_novo?`Item criado com o código ${j.codigo_novo}. `:'')+`Registrado. Saldo de ${j.nome}: ${Q(j.saldo)} ${j.unidade}`+(falhas?` (${falhas} anexo(s) não enviado(s))`:'')}catch(e){$('#fe').textContent=e.message}}
async function hist(){await carregar();
$('#m').innerHTML=hero('Histórico','Entradas e saídas, com notas fiscais anexadas')+`<div class="card"><div class="bar"><input id="hq" placeholder="Buscar item, NF, fornecedor..." oninput="tabHist()"><select id="hi" onchange="hist2()"><option value="">Todos os itens</option>${ITENS.map(i=>`<option value="${i.id}">${E(i.codigo)} — ${E(i.nome)}</option>`).join('')}</select><select id="ht" onchange="hist2()"><option value="">Todos os tipos</option><option value="entrada">Entradas</option><option value="saida">Saídas</option></select>
<select id="hs" onchange="hist2()"><option value="">Todos os setores</option>${SETORES.map(s=>`<option>${E(s)}</option>`).join('')}</select><input type="date" id="hd" title="De" onchange="hist2()"><input type="date" id="ha" title="Até" onchange="hist2()"><a class="btn o" id="hcsv">Exportar CSV</a></div><div class="tw" id="tb"></div></div>`;hist2()}
function filtroH(){return `item=${$('#hi').value}&tipo=${$('#ht').value}&setor=${encodeURIComponent($('#hs').value)}&de=${$('#hd').value}&ate=${$('#ha').value}`}
async function hist2(){MOVS=(await api('mov?'+filtroH())).mov;$('#hcsv').href=API+'export/mov.csv?'+filtroH();tabHist()}
function tabHist(){const q=N($('#hq').value),rows=MOVS.filter(r=>N(r.item+' '+r.codigo+' '+r.nf+' '+r.fornecedor+' '+r.motivo).includes(q));
$('#tb').innerHTML=rows.length?`<table><tr><th>Data</th><th>Tipo</th><th>Item</th><th class="num">Qtd</th><th class="num">Valor unit.</th><th class="num">Total</th><th>Validade</th><th>Setor / Fornecedor</th><th>Nota fiscal</th><th>Usuário</th><th></th></tr>${rows.map(r=>`<tr><td>${D(r.data)}</td><td><span class="tag ${r.tipo=='entrada'?'ok':'w'}">${r.tipo=='entrada'?'Entrada':'Saída'}</span></td><td>${E(r.item)}<br><small>${E(r.codigo)}</small></td><td class="num">${Q(r.qtd)} ${E(r.unidade)}</td><td class="num">${R(r.valor_unit)}</td><td class="num">${R(r.qtd*r.valor_unit)}</td><td>${D(r.validade)}</td><td>${E(r.tipo=='entrada'?r.fornecedor:r.setor)}${r.motivo?`<br><small>${E(r.motivo)}</small>`:''}</td>
<td>${r.nf?'NF '+E(r.nf)+'<br>':''}${r.notas.map(n=>`<a href="${API}anexo/${n.id}" target="_blank">${E(n.nome)}</a>${ADM?` <a href="#" onclick="delNota(${n.id});return false">✕</a>`:''}`).join('<br>')}${r.tipo=='entrada'?`<br><label class="btn s o" style="display:inline-block;margin:4px 0 0;cursor:pointer">+ NF<input type="file" hidden accept=".pdf,.xml,.png,.jpg,.jpeg" onchange="anexar(${r.id},this)"></label>`:''}</td><td>${E(r.usuario)}</td><td>${ADM?`<button class="btn s o" onclick="delMov(${r.id})">Excluir</button>`:''}</td></tr>`).join('')}</table>${MOVS.length>=1000?'<p class="muted">Mostrando as 1000 mais recentes; use os filtros de data.</p>':''}`:'<p>Nenhuma movimentação encontrada.</p>'}
async function anexar(id,el){const f=el.files[0];if(!f)return;const r=await fetch(API+'anexo/'+id+'?nome='+encodeURIComponent(f.name),{method:'POST',body:f});if(!r.ok)alert((await r.json()).erro);hist2()}
async function delNota(i){if(confirm('Remover este arquivo?')){await api('anexo/'+i,'DELETE');hist2()}}
async function delMov(i){if(confirm('Excluir esta movimentação? O saldo será recalculado.')){try{await api('mov/'+i,'DELETE');hist2()}catch(e){alert(e.message)}}}
async function repo(){const meses=$('#mc')?.value||1,j=await api('reposicao?meses='+meses);
$('#m').innerHTML=hero('Reposição','Itens abaixo do estoque mínimo e estimativa de compra',kp('Itens a repor',j.itens.length,j.itens.length?'#c0392b':''))+`<div class="card"><div class="bar"><div><label>Meses de cobertura</label><input type="number" id="mc" min="0" step="0.5" value="${meses}" onchange="repo()"></div>
<a class="btn" target="_blank" href="${API}reposicao.pdf?meses=${meses}">Gerar PDF</a>${ADM?`<button class="btn o" onclick="go('modelos')">Personalizar modelos</button>`:''}</div><div class="tw">${j.itens.length?`<table><tr><th>Item</th><th class="num">Atual</th><th class="num">Mínimo</th><th>Última compra</th><th class="num">Consumido desde então</th><th class="num">Consumo mensal</th><th class="num">Sugestão de compra</th></tr>${j.itens.map(i=>`<tr><td>${E(i.nome)}<br><small>${E(i.codigo)}</small></td><td class="num">${Q(i.saldo)} ${E(i.unidade)}</td><td class="num">${Q(i.minimo)}</td><td>${i.ultima?Q(i.ultima.qtd)+' '+E(i.unidade)+' em '+D(i.ultima.data):'—'}</td><td class="num">${i.ultima?Q(i.consumido)+(i.dias==0?' (hoje)':' em '+i.dias+' d'):'—'}</td><td class="num">${Q(i.taxa)}</td><td class="num"><b>${Q(i.sugestao)} ${E(i.unidade)}</b><br><small class="muted" style="white-space:normal;display:block;max-width:260px">${E(i.calculo)}</small></td></tr>`).join('')}</table>`:'<p>Nenhum item abaixo do mínimo.</p>'}</div></div>
<small class="muted">Sugestão = consumo médio mensal × meses de cobertura + (mínimo − atual), arredondada para cima. Consumo mensal = saídas dos últimos 30 a 90 dias, conforme o histórico do item. Sem consumo registrado, repete a última compra.</small>`}
let CFG=null;
const CAMPOS={atual_minimo:'Quantidade atual e estoque mínimo',localizacao:'Localização do item',ultima_compra:'Última compra (data, quantidade, valor, fornecedor)',consumido:'Consumido desde a última compra',consumo_mensal:'Consumo médio mensal',calculo:'Cálculo da estimativa, passo a passo',sugestao:'Estimativa de compra',valor:'Valor aproximado da compra'};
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
async function cad(){await carregar();const r=EDIT?ITENS.find(i=>i.id==EDIT):{codigo:'',nome:'',unidade:'un',minimo:0,localizacao:''};if(!EDIT)r.codigo=(await api('proximo-codigo')).codigo;
$('#m').innerHTML=hero('Cadastros','Itens do almoxarifado'+(ADM?' e setores':''))+`<div class="card"><h3>${EDIT?'Editar item':'Novo item'}</h3><div class="gr"><div><label>Código / código de barras</label><input id="c-cod" value="${E(r.codigo)}">${EDIT?'':'<small>Gerado automaticamente. Apague e digite o código do fabricante, se preferir (vazio = automático).</small>'}</div><div style="grid-column:span 2"><label>Nome</label><input id="c-nome" value="${E(r.nome)}"></div>
<div><label>Unidade</label>${selNovo('c-un',UNIDS,r.unidade,'Selecione...')}</div><div><label>Estoque mínimo</label><input type="number" step="any" min="0" id="c-min" value="${r.minimo}"></div><div><label>Localização</label>${selNovo('c-loc',LOCAIS,r.localizacao,'Sem localização')}</div></div>
<div class="err" id="fe"></div><button class="btn" onclick="salvarItem()">Salvar</button> ${EDIT?'<button class="btn o" onclick="EDIT=null;cad()">Cancelar</button>':''}</div>
<div class="card tw"><table><tr><th>Código</th><th>Nome</th><th>Un.</th><th class="num">Mínimo</th><th>Local</th><th></th></tr>${ITENS.map(i=>`<tr><td>${E(i.codigo)}</td><td>${E(i.nome)}</td><td>${E(i.unidade)}</td><td class="num">${Q(i.minimo)}</td><td>${E(i.localizacao)}</td><td class="num" style="white-space:nowrap"><button class="btn s o" onclick="EDIT=${i.id};cad();scrollTo(0,0)">Editar</button> ${ADM?`<button class="btn s o" onclick="delItem(${i.id})">Excluir</button>`:''}</td></tr>`).join('')}</table></div>
${ADM?`<div class="card"><h3>Setores</h3><div class="bar"><input id="c-set" placeholder="Novo setor" onkeydown="if(event.key=='Enter')addSet()"><button class="btn" onclick="addSet()">Adicionar</button></div>${SETORES.map(s=>`<div style="padding:6px 0;border-bottom:1px solid var(--l)">${E(s)} <button class="btn s o" style="float:right" onclick="delSet('${encodeURIComponent(s)}')">Excluir</button></div>`).join('')}</div>`:''}`}
async function salvarItem(){try{await api('itens'+(EDIT?'/'+EDIT:''),EDIT?'PUT':'POST',{codigo:$('#c-cod').value,nome:$('#c-nome').value,unidade:vSel('c-un')||'un',minimo:$('#c-min').value,localizacao:vSel('c-loc')});EDIT=null;cad()}catch(e){$('#fe').textContent=e.message}}
async function delItem(i){if(confirm('Excluir este item?')){try{await api('itens/'+i,'DELETE');cad()}catch(e){alert(e.message)}}}
async function addSet(){try{await api('setores','POST',{nome:$('#c-set').value});cad()}catch(e){alert(e.message)}}
async function delSet(n){if(confirm('Excluir o setor?')){try{await api('setores/'+n,'DELETE');cad()}catch(e){alert(e.message)}}}
new MutationObserver(()=>document.querySelectorAll('input:not([autocomplete]),textarea:not([autocomplete])').forEach(e=>e.setAttribute('autocomplete','off'))).observe(document.body,{childList:true,subtree:true});
boot()""" + '</script></body></html>')
