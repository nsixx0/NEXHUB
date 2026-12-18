#!/usr/bin/env python3
"""NexLog Compras (Mercado Livre) - módulo do NexLog Hub. Não roda sozinho: execute  python nexlog.py"""
import csv, io, os, shutil, secrets, sqlite3
from datetime import date, timedelta
from urllib.parse import unquote, quote, urlparse, parse_qs
from tema import CSS, JS_COMUM, HEAD_TEMA
import seguranca

BASE = ""    # pasta do hub (definida pelo hub)
ANEXOS = ""  # pasta das notas fiscais (definida pelo hub)
EXT_OK = (".pdf", ".xml", ".png", ".jpg", ".jpeg")


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS cmp_compras(id INTEGER PRIMARY KEY, data TEXT, produto TEXT, qtd REAL, valor REAL,
      forma TEXT, status TEXT, setor TEXT, devolucao REAL DEFAULT 0, obs TEXT, criado_por TEXT, criado_em TEXT, nf TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS cmp_setores(id INTEGER PRIMARY KEY, nome TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS cmp_formas(id INTEGER PRIMARY KEY, nome TEXT UNIQUE, tipo TEXT DEFAULT 'comum');
    CREATE TABLE IF NOT EXISTS cmp_notas(id INTEGER PRIMARY KEY, compra_id INTEGER, nome TEXT, arquivo TEXT, enviado_por TEXT, enviado_em TEXT);
    CREATE TABLE IF NOT EXISTS cmp_config(chave TEXT PRIMARY KEY, valor TEXT);""")
    # pagamento dividido: 2ª forma e o valor pago nela (valor = total da compra; 1ª forma = valor - valor2)
    # arquivo: vazio = compra ativa; '2026-S2' = arquivada nesse semestre
    cols = [r[1] for r in c.execute("PRAGMA table_info(cmp_compras)")]
    for col, ddl in (("forma2", "TEXT DEFAULT ''"), ("valor2", "REAL DEFAULT 0"), ("arquivo", "TEXT DEFAULT ''")):
        if col not in cols: c.execute(f"ALTER TABLE cmp_compras ADD COLUMN {col} {ddl}")
    os.makedirs(ANEXOS, exist_ok=True)
    # o arquivamento automático só vale para semestres encerrados depois desta data (o passado é decidido pelo administrador)
    c.execute("INSERT OR IGNORE INTO cmp_config(chave,valor) VALUES('auto_desde',?)", (date.today().isoformat(),))
    migrar(c)
    if not c.execute("SELECT 1 FROM cmp_formas").fetchone():
        c.executemany("INSERT INTO cmp_formas(nome,tipo) VALUES(?,?)", [("Boleto", "boleto"), ("Pix", "comum"), ("Cartão de crédito", "comum"), ("Saldo Mercado Pago", "saldo")])
    for (st,) in c.execute("SELECT DISTINCT setor FROM cmp_compras WHERE setor!=''").fetchall(): c.execute("INSERT OR IGNORE INTO cmp_setores(nome) VALUES(?)", (st,))
    c.commit()


def migrar(c):
    """Importa o compras.db do app antigo (compras, setores, formas, notas, usuários) e a pasta notas/. Roda uma única vez."""
    arq = os.path.join(BASE, "compras.db")
    if not os.path.exists(arq) or c.execute("SELECT 1 FROM cmp_compras").fetchone(): return
    try:
        o = sqlite3.connect(arq); o.row_factory = sqlite3.Row
        cols = [r[1] for r in o.execute("PRAGMA table_info(compras)")]
        nc = nn = nu = 0
        for r in o.execute("SELECT * FROM compras"):
            c.execute("INSERT INTO cmp_compras(id,data,produto,qtd,valor,forma,status,setor,devolucao,obs,criado_por,criado_em,nf) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (r["id"], r["data"], r["produto"], r["qtd"], r["valor"], r["forma"], r["status"], r["setor"], r["devolucao"], r["obs"],
                       r["criado_por"], r["criado_em"], r["nf"] if "nf" in cols else "")); nc += 1
        for r in o.execute("SELECT nome FROM setores"): c.execute("INSERT OR IGNORE INTO cmp_setores(nome) VALUES(?)", (r[0],))
        for r in o.execute("SELECT nome,tipo FROM formas"): c.execute("INSERT OR IGNORE INTO cmp_formas(nome,tipo) VALUES(?,?)", (r[0], r[1]))
        for r in o.execute("SELECT * FROM notas"):
            c.execute("INSERT INTO cmp_notas(id,compra_id,nome,arquivo,enviado_por,enviado_em) VALUES(?,?,?,?,?,?)",
                      (r["id"], r["compra_id"], r["nome"], r["arquivo"], r["enviado_por"], r["enviado_em"])); nn += 1
        pasta = os.path.join(BASE, "notas")
        if os.path.isdir(pasta):
            for f in os.listdir(pasta):
                if not os.path.exists(os.path.join(ANEXOS, f)): shutil.copy2(os.path.join(pasta, f), ANEXOS)
        for r in o.execute("SELECT * FROM users"):
            adm = r["role"] == "admin"
            e = c.execute("SELECT id FROM users WHERE username=?", (r["username"],)).fetchone()
            if e: uid = e[0]
            else:
                uid = c.execute("INSERT INTO users(username,nome,salt,hash,is_admin,must_change,ativo) VALUES(?,?,?,?,?,?,?)",
                                (r["username"], r["nome"], r["salt"], r["hash"], 1 if adm else 0, r["must_change"], r["ativo"])).lastrowid; nu += 1
            c.execute("INSERT OR REPLACE INTO app_perm(user_id,app,papel) VALUES(?,?,?)", (uid, "compras", "admin" if adm else "user"))
        o.close(); c.commit()
        print(f"*** Importado de compras.db: {nc} compras, {nn} notas, {nu} usuários (mesmas senhas) ***")
    except Exception as e:
        c.rollback(); print("ATENÇÃO: falha ao importar o compras.db:", e)


# ---------- arquivamento semestral (S1 = jan-jun, S2 = jul-dez; chave "2026-S2") ----------
def sem_de(d): return f"{d[:4]}-S{1 if int(d[5:7]) <= 6 else 2}"
def rot(k): return f"{k[6]}º semestre de {k[:4]}"
def inicio_sem(hoje): return date(hoje.year, 1 if hoje.month <= 6 else 7, 1)
def fim_sem(k): return f"{k[:4]}-06-30" if k[6] == "1" else f"{k[:4]}-12-31"


def pendentes(c, hoje=None):
    """Semestres já encerrados que ainda têm compras ativas (ex.: ['2026-S2'])."""
    hoje = hoje or date.today()
    return sorted({sem_de(r[0]) for r in c.execute("SELECT data FROM cmp_compras WHERE arquivo='' AND data<?", (inicio_sem(hoje).isoformat(),)) if len(r[0] or "") == 10})


def arquivar_semestre(c, ano, sem, hoje=None):
    """Marca as compras do semestre como arquivadas e move as notas para anexos/compras/arquivo/<chave>/. Só semestres encerrados."""
    hoje = hoje or date.today()
    if sem not in (1, 2) or not 2000 <= ano <= 2100: raise ValueError("Semestre inválido")
    chave = f"{ano}-S{sem}"; ini = f"{ano}-{'01' if sem == 1 else '07'}-01"; fim = fim_sem(chave)
    if fim >= hoje.isoformat(): raise ValueError("Esse semestre ainda não terminou")
    ids = [r[0] for r in c.execute("SELECT id FROM cmp_compras WHERE arquivo='' AND data BETWEEN ? AND ?", (ini, fim))]
    if not ids: raise ValueError("Não há compras ativas nesse semestre")
    pasta = os.path.join(ANEXOS, "arquivo", chave); os.makedirs(pasta, exist_ok=True)
    for cid in ids:
        for n in c.execute("SELECT id,arquivo FROM cmp_notas WHERE compra_id=?", (cid,)).fetchall():
            if n["arquivo"].startswith("arquivo/"): continue
            nome = os.path.basename(n["arquivo"])
            try: shutil.move(os.path.join(ANEXOS, n["arquivo"]), os.path.join(pasta, nome))
            except OSError: continue
            c.execute("UPDATE cmp_notas SET arquivo=? WHERE id=?", (f"arquivo/{chave}/{nome}", n["id"]))
        c.execute("UPDATE cmp_compras SET arquivo=? WHERE id=?", (chave, cid))
    c.commit(); return len(ids)


_AUTO = {"dia": ""}
def auto_arquivar(c):
    """Passada 1 semana do fim do semestre, arquiva sozinho (só semestres encerrados após a ativação do recurso). Checa 1x por dia; devolve o nº de compras arquivadas."""
    hoje = date.today(); total = 0
    if _AUTO["dia"] == hoje.isoformat(): return 0
    _AUTO["dia"] = hoje.isoformat()
    try:
        if hoje < inicio_sem(hoje) + timedelta(days=7): return 0
        r = c.execute("SELECT valor FROM cmp_config WHERE chave='auto_desde'").fetchone(); desde = r[0] if r else hoje.isoformat()
        for k in pendentes(c, hoje):
            if fim_sem(k) < desde: continue
            try: n = arquivar_semestre(c, int(k[:4]), int(k[6]), hoje)
            except ValueError: continue
            total += n
            c.execute("INSERT INTO auditoria(quando,usuario,ip,evento,app,detalhe) VALUES(datetime('now','localtime'),'Sistema','',?,'compras',?)",
                      (f"arquivou automaticamente o {rot(k)}", f"{n} compra(s) e respectivas notas movidas para o arquivo")); c.commit()
    except Exception as e: print("ATENÇÃO: falha no arquivamento automático:", e)
    return total


def saldo(c):
    # devolução de compra com boleto CONCLUÍDO entra no saldo MP automaticamente; a parte paga com saldo MP sai dele
    # (soma TODAS as compras, inclusive as arquivadas)
    cred = c.execute("SELECT COALESCE(SUM(devolucao),0) FROM cmp_compras WHERE status='Concluído' AND (forma IN (SELECT nome FROM cmp_formas WHERE tipo='boleto') OR forma2 IN (SELECT nome FROM cmp_formas WHERE tipo='boleto'))").fetchone()[0]
    deb = c.execute("SELECT COALESCE(SUM(CASE WHEN forma IN (SELECT nome FROM cmp_formas WHERE tipo='saldo') THEN valor-valor2 ELSE 0 END "
                    "+ CASE WHEN forma2 IN (SELECT nome FROM cmp_formas WHERE tipo='saldo') THEN valor2 ELSE 0 END),0) FROM cmp_compras").fetchone()[0]
    return round(cred - deb, 2)


CAMPOS = (("data", "Data"), ("produto", "Produto"), ("qtd", "Qtd"), ("valor", "Valor"), ("forma", "Forma"), ("status", "Situação"),
          ("setor", "Setor"), ("devolucao", "Devolução"), ("obs", "Obs."), ("nf", "NF"), ("forma2", "2ª forma"), ("valor2", "Valor 2ª forma"))


def _f(x):
    return ("%g" % x) if isinstance(x, float) else str(x if x is not None else "")


def bolval(tp, f1, f2, valor, valor2):
    """Quanto da compra foi pago em formas do tipo boleto (limite da devolução)."""
    return round((valor - valor2 if tp.get(f1) == "boleto" else 0) + (valor2 if tp.get(f2) == "boleto" else 0), 2)


def salvar(c, d, i, u, h=None):
    """Valida TUDO que vem do navegador (formas, setores e situação só aceitam valores cadastrados)."""
    f = seguranca.texto(d, "forma", 80, True, "a forma de pagamento")
    tp = {r[0]: r[1] for r in c.execute("SELECT nome,tipo FROM cmp_formas")}
    if f not in tp: raise ValueError("Forma de pagamento inválida")
    valor = seguranca.numero(d, "valor", "Valor")
    f2 = seguranca.texto(d, "forma2", 80); v2 = 0.0
    if f2:
        if f2 not in tp: raise ValueError("2ª forma de pagamento inválida")
        if f2 == f: raise ValueError("As duas formas de pagamento devem ser diferentes")
        v2 = seguranca.numero(d, "valor2", "Valor da 2ª forma")
        if not 0 < v2 < valor: raise ValueError("O valor da 2ª forma deve ser maior que zero e menor que o valor total")
    bol = tp[f] == "boleto" or tp.get(f2) == "boleto"
    bv = bolval(tp, f, f2, valor, v2)
    status = seguranca.texto(d, "status", 20) if bol else ""
    if bol and status not in ("Em análise", "Concluído"): raise ValueError("Situação do boleto inválida")
    setor = seguranca.texto(d, "setor", 80)
    if setor and not c.execute("SELECT 1 FROM cmp_setores WHERE nome=?", (setor,)).fetchone(): raise ValueError("Setor inválido")
    v = (seguranca.data_iso(d.get("data")), seguranca.texto(d, "produto", 200, True, "o produto"), seguranca.numero(d, "qtd", "Quantidade", 0, 1e7),
         valor, f, status, setor, seguranca.numero(d, "devolucao", "Devolução") if bol else 0,
         seguranca.texto(d, "obs", 1000), seguranca.texto(d, "nf", 60), f2, v2)
    if v[7] > bv + 0.001: raise ValueError("A devolução não pode ser maior que o valor pago no boleto")
    if c.execute("SELECT 1 FROM cmp_compras WHERE arquivo=?", (sem_de(v[0]),)).fetchone(): raise ValueError("O semestre dessa data já está arquivado; use uma data do semestre atual")
    if i is None:
        i = c.execute("INSERT INTO cmp_compras(data,produto,qtd,valor,forma,status,setor,devolucao,obs,nf,forma2,valor2,criado_por,criado_em) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))",
                      v + (u["nome"],)).lastrowid
        c.commit()
        if h: h.log(u, "compras", f"lançou a compra #{i}: {v[1]}", f"{v[0]} · {_f(v[3])} · {v[4]}" + (f" + {v[10]} {_f(v[11])}" if v[10] else "") + (f" · setor {v[6]}" if v[6] else ""))
    else:
        old = c.execute("SELECT * FROM cmp_compras WHERE id=?", (i,)).fetchone()
        if not old: raise ValueError("Compra não encontrada")
        if old["arquivo"]: raise ValueError("Compra arquivada: somente leitura")
        dif = [f"{nome}: {_f(old[k])} → {_f(v[n])}" for n, (k, nome) in enumerate(CAMPOS) if _f(old[k]) != _f(v[n])]
        c.execute("UPDATE cmp_compras SET data=?,produto=?,qtd=?,valor=?,forma=?,status=?,setor=?,devolucao=?,obs=?,nf=?,forma2=?,valor2=? WHERE id=?", v + (i,))
        c.commit()
        if h and dif: h.log(u, "compras", f"editou a compra #{i}: {old['produto']}", "; ".join(dif))
    return i


def avisos(c):
    """Avisos do Hub: semestre encerrado aguardando arquivamento."""
    auto_arquivar(c); hoje = date.today(); lim = (inicio_sem(hoje) + timedelta(days=7)).strftime("%d/%m/%Y")
    r = c.execute("SELECT valor FROM cmp_config WHERE chave='auto_desde'").fetchone(); desde = r[0] if r else ""
    return [{"texto": f"{rot(k)} encerrado: o administrador pode arquivar" + (f" até {lim} (depois é automático)" if fim_sem(k) >= desde else ""), "nivel": "info"} for k in pendentes(c, hoje)]


def handle(h, c, m, sub, u, papel):
    adm = papel == "admin"
    if auto_arquivar(c): h._mut = True  # força o backup após um arquivamento automático
    if m == "GET" and sub == "/": return h.send(PAGE.encode(), ctype="text/html")
    if sub == "/api/compras" and m == "GET":
        arq = parse_qs(urlparse(h.path).query).get("arquivo", [""])[0]
        rows = [dict(r) for r in c.execute("SELECT * FROM cmp_compras WHERE arquivo=? ORDER BY data DESC, id DESC", (arq,))]
        nt = {}
        for n in c.execute("SELECT id,compra_id,nome FROM cmp_notas ORDER BY id"): nt.setdefault(n["compra_id"], []).append({"id": n["id"], "nome": n["nome"]})
        return h.send({"compras": rows, "saldo": saldo(c), "notas": nt, "pendentes": pendentes(c),
                       "arquivos": [r[0] for r in c.execute("SELECT DISTINCT arquivo FROM cmp_compras WHERE arquivo<>'' ORDER BY arquivo DESC")],
                       "setores": [r[0] for r in c.execute("SELECT nome FROM cmp_setores ORDER BY nome")],
                       "formas": [dict(r) for r in c.execute("SELECT nome,tipo FROM cmp_formas ORDER BY id")]})
    if sub == "/api/compras" and m == "POST": return h.send({"ok": 1, "id": salvar(c, h.body(), None, u, h)})
    if sub.startswith("/api/compras/"):
        i = int(sub.split("/")[-1])
        if m == "PUT": salvar(c, h.body(), i, u, h); return h.send({"ok": 1})
        if m == "DELETE":
            if not adm: return h.send({"erro": "Somente o administrador exclui"}, 403)
            old = c.execute("SELECT * FROM cmp_compras WHERE id=?", (i,)).fetchone()
            if old and old["arquivo"]: return h.send({"erro": "Compra arquivada: somente leitura"}, 400)
            if old: h.log(u, "compras", f"excluiu a compra #{i}: {old['produto']}", f"{old['data']} · {_f(old['valor'])} · {old['forma']}" + (f" + {old['forma2']} {_f(old['valor2'])}" if old['forma2'] else "") + f" · setor {old['setor']} · lançada por {old['criado_por']}")
            for n in c.execute("SELECT arquivo FROM cmp_notas WHERE compra_id=?", (i,)).fetchall():
                try: os.remove(os.path.join(ANEXOS, n[0]))
                except OSError: pass
            c.execute("DELETE FROM cmp_notas WHERE compra_id=?", (i,)); c.execute("DELETE FROM cmp_compras WHERE id=?", (i,)); c.commit(); return h.send({"ok": 1})
    if sub.startswith("/api/notas/") and m == "POST":
        cid = int(sub.split("/")[-1])
        if not c.execute("SELECT 1 FROM cmp_compras WHERE id=?", (cid,)).fetchone(): return h.send({"erro": "Compra não encontrada"}, 404)
        if c.execute("SELECT 1 FROM cmp_compras WHERE id=? AND arquivo<>''", (cid,)).fetchone(): return h.send({"erro": "Compra arquivada: somente leitura"}, 400)
        nome = os.path.basename(unquote(parse_qs(urlparse(h.path).query).get("nome", ["nota"])[0]))[-150:]
        ext = os.path.splitext(nome)[1].lower()
        if ext not in EXT_OK: return h.send({"erro": "Formato não permitido (use PDF, XML, PNG ou JPG)"}, 400)
        dados = seguranca.ler_upload(h)
        if not seguranca.anexo_ok(ext, dados): return h.send({"erro": "O conteúdo do arquivo não corresponde ao formato informado"}, 400)
        arq = f"{cid}_{secrets.token_hex(4)}_" + "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in nome)
        with open(os.path.join(ANEXOS, arq), "wb") as fh: fh.write(dados)
        c.execute("INSERT INTO cmp_notas(compra_id,nome,arquivo,enviado_por,enviado_em) VALUES(?,?,?,?,datetime('now','localtime'))", (cid, nome, arq, u["nome"]))
        c.commit(); h.log(u, "compras", f"anexou a nota «{nome}» à compra #{cid}"); return h.send({"ok": 1})
    if sub.startswith("/api/nota/"):
        r = c.execute("SELECT * FROM cmp_notas WHERE id=?", (int(sub.split("/")[-1]),)).fetchone()
        if not r: return h.send({"erro": "Arquivo não encontrado"}, 404)
        if m == "DELETE":
            if not adm: return h.send({"erro": "Somente o administrador remove arquivos"}, 403)
            if r["arquivo"].startswith("arquivo/"): return h.send({"erro": "Compra arquivada: somente leitura"}, 400)
            try: os.remove(os.path.join(ANEXOS, r["arquivo"]))
            except OSError: pass
            c.execute("DELETE FROM cmp_notas WHERE id=?", (r["id"],)); c.commit()
            h.log(u, "compras", f"removeu a nota «{r['nome']}» da compra #{r['compra_id']}"); return h.send({"ok": 1})
        ct, cab = seguranca.cabecalhos_download(os.path.splitext(r["arquivo"])[1], r["nome"], quote)
        with open(os.path.join(ANEXOS, r["arquivo"]), "rb") as fh:  # notas arquivadas ficam em arquivo/<semestre>/
            return h.send(fh.read(), ctype=ct, extra=cab)
    if sub in ("/api/setores", "/api/formas") or sub.startswith(("/api/setores/", "/api/formas/")):
        if not adm: return h.send({"erro": "Somente administrador"}, 403)
        tb = "cmp_setores" if "setores" in sub else "cmp_formas"
        if m == "POST":
            d = h.body(); nome = d.get("nome", "").strip()
            if not nome: return h.send({"erro": "Informe o nome"}, 400)
            tipo = d.get("tipo") if d.get("tipo") in ("comum", "boleto", "saldo") else "comum"
            try:
                if tb == "cmp_setores": c.execute("INSERT INTO cmp_setores(nome) VALUES(?)", (nome,))
                else: c.execute("INSERT INTO cmp_formas(nome,tipo) VALUES(?,?)", (nome, tipo))
            except sqlite3.IntegrityError: return h.send({"erro": "Já existe um cadastro com esse nome"}, 400)
            c.commit(); h.log(u, "compras", f"cadastrou {'o setor' if tb == 'cmp_setores' else 'a forma de pagamento'} «{nome}»"); return h.send({"ok": 1})
        if m == "DELETE":
            nome = unquote(sub.split("/")[-1]); col = "setor" if tb == "cmp_setores" else "forma"
            q = f"SELECT 1 FROM cmp_compras WHERE {col}=?" + (" OR forma2=?" if col == "forma" else "")
            if c.execute(q, (nome,) * (2 if col == "forma" else 1)).fetchone(): return h.send({"erro": "Está em uso por compras já lançadas; não é possível excluir"}, 400)
            c.execute(f"DELETE FROM {tb} WHERE nome=?", (nome,)); c.commit()
            h.log(u, "compras", f"excluiu {'o setor' if tb == 'cmp_setores' else 'a forma de pagamento'} «{nome}»"); return h.send({"ok": 1})
    if sub.startswith("/api/devolver/") and m == "POST":
        cid = int(sub.split("/")[-1])
        r = c.execute("SELECT valor,valor2,forma,forma2,arquivo FROM cmp_compras WHERE id=?", (cid,)).fetchone()
        if not r: return h.send({"erro": "Compra não encontrada"}, 404)
        if r["arquivo"]: return h.send({"erro": "Compra arquivada: somente leitura"}, 400)
        bv = bolval({x[0]: x[1] for x in c.execute("SELECT nome,tipo FROM cmp_formas")}, r["forma"], r["forma2"], r["valor"], r["valor2"])
        if not bv: return h.send({"erro": "A devolução rápida vale para compras pagas com boleto"}, 400)
        desf = bool(h.body().get("desfazer"))
        c.execute("UPDATE cmp_compras SET devolucao=? WHERE id=?", (0 if desf else bv, cid))
        c.commit(); h.log(u, "compras", f"{'desfez a devolução' if desf else 'devolveu o valor do boleto'} da compra #{cid}", _f(bv)); return h.send({"ok": 1})
    if sub == "/api/arquivar" and m == "POST":
        if not adm: return h.send({"erro": "Somente o administrador arquiva"}, 403)
        k = str(h.body().get("semestre") or "")
        if not (len(k) == 7 and k[:4].isdigit() and k[4:6] == "-S" and k[6] in ("1", "2")): raise ValueError("Semestre inválido")
        n = arquivar_semestre(c, int(k[:4]), int(k[6]))
        h.log(u, "compras", f"arquivou o {rot(k)}", f"{n} compra(s) e respectivas notas")
        return h.send({"ok": 1, "n": n})
    if sub == "/api/export.csv":
        o = io.StringIO(); w = csv.writer(o, delimiter=";")
        w.writerow(["Data", "Produto", "Qtd", "Valor", "Forma", "Forma 2", "Valor 2ª forma", "Status boleto", "Setor", "NF", "Devolução", "Obs", "Lançado por", "Arquivo"])
        for r in c.execute("SELECT * FROM cmp_compras ORDER BY data"):
            w.writerow([r["data"], r["produto"], r["qtd"], str(r["valor"]).replace(".", ","), r["forma"], r["forma2"], str(r["valor2"]).replace(".", ","), r["status"], r["setor"], r["nf"],
                        str(r["devolucao"]).replace(".", ","), r["obs"], r["criado_por"], r["arquivo"]])
        return h.send(("﻿" + o.getvalue()).encode(), ctype="text/csv", extra={"Content-Disposition": "attachment; filename=compras.csv"})
    return h.send({"erro": "Não encontrado"}, 404)


PAGE = ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>NexLog Compras</title>' + HEAD_TEMA + '<style>' + CSS +
        '#fm:not(:empty){position:fixed;inset:0;background:#0008;z-index:50;display:flex;align-items:flex-start;justify-content:center;overflow:auto;padding:4vh 3vw}#fm .card{width:min(900px,100%);margin:0}'
        'main{padding:20px 2vw 90px}.tw{overflow:visible}table.fx{table-layout:fixed;width:100%}table.fx td,table.fx th{word-break:break-word;overflow-wrap:anywhere;padding:8px 6px;font-size:13px;vertical-align:top}'
        'table.fx th{position:sticky;top:0;z-index:2}.ac{display:flex;flex-wrap:wrap;gap:4px}.ac .btn{padding:4px 9px;font-size:12px;text-align:center;flex:1 1 auto}.hero{padding:26px 40px}'
        '</style></head><body><div id="app"></div><script>' + JS_COMUM + r"""const N=s=>String(s??'').normalize('NFD').replace(/[̀-ͯ]/g,'').toLowerCase(),E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),$=s=>document.querySelector(s),R=n=>Number(n||0).toLocaleString('pt-BR',{style:'currency',currency:'BRL'});
let ARQ='',ARQS=[],PEND=[],SEL=new Set(),VIS=[],FORMAS=[],SETORES=[],NOTAS={},ME,DATA=[],SALDO=0,VIEW='compras',EDIT=null,SPL=false,ORD={k:'data',d:-1},F={q:'',de:'',ate:'',setor:'',forma:''};
async function api(p,m='GET',b){const r=await fetch('/compras/api/'+p,{method:m,headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
 if(r.status==401){location='/';throw new Error('Sessão expirada')}
 const j=r.headers.get('content-type').includes('json')?await r.json():null;if(!r.ok)throw new Error(j?.erro||'Erro');return j}
async function boot(){const r=await fetch('/api/me');if(!r.ok){location='/';return}ME=await r.json();ME.role=(ME.apps.find(a=>a.id=='compras')||{}).papel||'user';shell();avisoBackup()}
function shell(){const adm=ME.role=='admin';$('#app').innerHTML=`<div class="top"><span>NexLog — Controle de compras (Mercado Livre)</span>${TEMA_BTN}</div>
<div class="nav"><button class="hb" onclick="menuAbrir()" aria-label="Abrir menu"><i></i><i></i><i></i></button><a href="/" class="logoa" title="Voltar ao Hub" aria-label="Voltar ao Hub"><img src="/logo.png" class="logo" alt="" onerror="this.style.display='none'"></a><span class="sp"></span><span>${E(ME.nome)}</span><button class="btn" onclick="sair()">Sair</button></div>
${drawer([{s:'Navegação'},{href:'/',t:'Hub',ic:'hub'},{id:'compras',t:'Compras',ic:'compras'}].concat(adm?[{id:'cfg',t:'Cadastros',ic:'cad'}]:[]).concat([{s:'Ferramentas'},{href:'/compras/api/export.csv',t:'Exportar CSV',ic:'csv'}]).concat(adm?[{href:'/#historico-compras',t:'Histórico de edições',ic:'hist'}]:[]),ME.nome)}<main id="m"></main>`;go(VIEW)}
async function sair(){await fetch('/api/logout',{method:'POST'});location='/'}
function go(v){VIEW=v;if(v!='compras'){const b=$('#selbar');if(b)b.style.display='none'}menuFechar();marcaMenu(v);v=='compras'?load():cfg()}
async function load(){const j=await api('compras'+(ARQ?'?arquivo='+encodeURIComponent(ARQ):''));DATA=j.compras;SALDO=j.saldo;NOTAS=j.notas;SETORES=j.setores;FORMAS=j.formas;ARQS=j.arquivos;PEND=j.pendentes;drawCompras()}
const rotArq=k=>k[6]+'º semestre de '+k.slice(0,4);
function setArq(v){ARQ=v;SEL.clear();F={q:'',de:'',ate:'',setor:'',forma:''};load()}
async function arquivarSem(k){if(!confirm('Arquivar o '+rotArq(k)+'? As compras e notas desse período saem da lista ativa e ficam em "Arquivo", somente leitura. O saldo Mercado Pago não muda.'))return;try{const j=await api('arquivar','POST',{semestre:k});alert(j.n+' compra(s) arquivada(s).');load()}catch(e){alert(e.message)}}
function drawCompras(){
$('#m').innerHTML=`<div class="hero"><div><h1>Compras</h1><p>Lançamentos do Mercado Livre</p></div>
<div class="k">Total lançado<br><b id="k-tot"></b><br><small id="k-sub" class="muted"></small></div><div class="k">Boletos em análise<br><b id="k-pend"></b></div><div class="k">Saldo Mercado Pago<br><b style="color:${SALDO<0?'var(--er)':'var(--gd)'}">${R(SALDO)}</b></div></div>
<div class="card"><div class="fhead"><input class="busca" id="q" placeholder="Buscar produto, observação ou NF..." value="${E(F.q)}" oninput="F.q=this.value;tabela()">${ARQ?'':'<button class="btn" onclick="abrirForm()">+ Nova compra</button>'}<select style="width:auto" onchange="setArq(this.value)"><option value="">Compras ativas</option>${ARQS.map(a=>`<option value="${a}" ${a==ARQ?'selected':''}>Arquivo: ${rotArq(a)}</option>`).join('')}</select>${ME.role=='admin'?PEND.map(k=>`<button class="btn o" onclick="arquivarSem('${k}')">Arquivar ${rotArq(k)}</button>`).join(''):''}
<div class="fwrap"><button class="btn o" onclick="filtrosAbrir(this)">Filtros<span class="badge" id="fcnt"></span></button><div class="fpanel hide">
<div class="gr"><div><label>De</label><input type="date" id="fde" value="${F.de}" onchange="F.de=this.value;tabela()"></div><div><label>Até</label><input type="date" id="fate" value="${F.ate}" onchange="F.ate=this.value;tabela()"></div>
<div><label>Setor</label><select id="fs" onchange="F.setor=this.value;tabela()"><option value="">Todos os setores</option>${[...new Set([...SETORES,...DATA.map(r=>r.setor)].filter(Boolean))].map(s=>`<option ${s==F.setor?'selected':''}>${E(s)}</option>`).join('')}</select></div>
<div><label>Forma de pagamento</label><select id="ff" onchange="F.forma=this.value;tabela()"><option value="">Todas as formas</option>${FORMAS.map(f=>`<option ${f.nome==F.forma?'selected':''}>${E(f.nome)}</option>`).join('')}</select></div></div>
<div class="rap"><button class="btn s o" onclick="periodo(0)">Este mês</button><button class="btn s o" onclick="periodo(-1)">Mês passado</button></div>
<div class="acoes"><button class="btn s o" onclick="limpaF()">Limpar filtros</button><button class="btn s" onclick="filtrosFechar()">Fechar</button></div></div></div></div><div class="tw" id="tb"></div></div><div id="fm"></div>`;tabela()}
function periodo(off){const [a,b]=periodoMes(off);F.de=a;F.ate=b;$('#fde').value=a;$('#fate').value=b;tabela()}
function selUm(id,on){on?SEL.add(id):SEL.delete(id);selBarra()}
function selTodos(on){VIS.forEach(id=>on?SEL.add(id):SEL.delete(id));document.querySelectorAll('.ck-r').forEach(e=>e.checked=on);selBarra()}
function selLimpar(){SEL.clear();document.querySelectorAll('.ck-r').forEach(e=>e.checked=false);selBarra()}
function selBarra(){const a=DATA.filter(r=>SEL.has(r.id)),t=a.reduce((s,r)=>s+r.valor,0);let b=$('#selbar');
if(!b){b=document.createElement('div');b.id='selbar';b.style.cssText='position:fixed;left:0;right:0;bottom:0;z-index:40;background:#1e293b;color:#fff;padding:12px 6vw;display:flex;gap:16px;align-items:center;justify-content:center;flex-wrap:wrap;box-shadow:0 -4px 16px #0005';document.body.appendChild(b)}
b.style.display=a.length?'flex':'none';b.innerHTML=`<span>${a.length} selecionada(s)</span><b style="font-size:20px">Soma: ${R(t)}</b><button class="btn s" onclick="selLimpar()">Limpar seleção</button>`;
const c=$('#ck-all');if(c)c.checked=VIS.length>0&&VIS.every(id=>SEL.has(id))}
function limpaF(){F={q:'',de:'',ate:'',setor:'',forma:''};drawCompras()}
function ordenar(k){ORD=ORD.k==k?{k,d:-ORD.d}:{k,d:1};tabela()}
const seta=k=>ORD.k==k?(ORD.d>0?' ▲':' ▼'):'';
function tabela(){const q=N(F.q.trim());
let rows=DATA.filter(r=>N(r.produto+' '+r.obs+' '+r.nf).includes(q)&&(!F.setor||r.setor==F.setor)&&(!F.forma||r.forma==F.forma||r.forma2==F.forma)&&(!F.de||r.data>=F.de)&&(!F.ate||r.data<=F.ate));
const k=ORD.k,num=k=='qtd'||k=='valor';rows.sort((a,b)=>{const x=num?a[k]:N(a[k]),y=num?b[k]:N(b[k]);return (x<y?-1:x>y?1:b.id-a.id)*ORD.d});
const tot=rows.reduce((s,r)=>s+r.valor-(r.devolucao||0),0),pend=rows.filter(r=>r.status=='Em análise').reduce((s,r)=>s+bolVal(r),0),nf=['de','ate','setor','forma'].filter(x=>F[x]).length;
$('#k-tot').textContent=R(tot);$('#k-pend').textContent=R(pend);$('#k-sub').textContent=ARQ?'(arquivo: '+rotArq(ARQ)+')':(nf||F.q)?'(somente o que está filtrado)':'';$('#fcnt').textContent=nf||'';
const th=(k,t,w)=>`<th class="ord" style="width:${w}%" onclick="ordenar('${k}')">${t}${seta(k)}</th>`;
$('#tb').innerHTML='<table class="fx">'+'<tr><th style="width:3%"><input type="checkbox" id="ck-all" style="width:auto" onchange="selTodos(this.checked)"></th>'+th('data','Data',7)+th('produto','Produto',15)+th('qtd','Qtd',4)+th('valor','Valor',8)+th('forma','Pagamento',14)+th('setor','Setor',8)+'<th style="width:13%">Nota fiscal</th><th style="width:10%">Devolução</th><th style="width:18%"></th></tr>'+rows.map(r=>`<tr><td><input type="checkbox" class="ck-r" style="width:auto" ${SEL.has(r.id)?'checked':''} onchange="selUm(${r.id},this.checked)"></td><td>${E(r.data.split('-').reverse().join('/'))}</td><td>${E(r.produto)}<br><small>${E(r.obs)}</small></td><td>${r.qtd}</td><td>${R(r.valor)}</td>
<td>${pagTxt(r)}${r.status?` <span class="tag ${r.status=='Concluído'?'ok':'an'}">${E(r.status)}</span>`:''}</td><td>${E(r.setor)}</td><td>${r.nf?'NF '+E(r.nf)+'<br>':''}${(NOTAS[r.id]||[]).map(n=>`<a href="/compras/api/nota/${n.id}" target="_blank">${E(n.nome)}</a>`).join('<br>')}</td><td>${devCell(r)}</td>
<td><div class="ac">${ARQ?'<span class="tag an">Arquivada</span>':btnDev(r)+`<button class="btn s o" onclick="abrirForm(${r.id})">Editar</button><button class="btn s o" onclick="abrirForm(${r.id},1)">Duplicar</button>${ME.role=='admin'?`<button class="btn s o" onclick="del(${r.id})">Excluir</button>`:''}`}</div></td></tr>`).join('')+'</table>'+(rows.length?'':'<p>Nenhuma compra encontrada.</p>');VIS=rows.map(r=>r.id);selBarra()}
function abrirForm(id,dup){let r=DATA.find(x=>x.id==id);const hoje=isoData(new Date());
 if(r&&dup){r={...r,data:hoje,status:'Em análise',devolucao:0,nf:''};EDIT=null}else if(r){EDIT=id}else{r={data:hoje,forma:'Boleto',status:'Em análise',qtd:1};EDIT=null}
$('#fm').innerHTML=`<div class="card"><h3>${EDIT?'Editar':dup?'Duplicar':'Nova'} compra</h3><div class="gr"><div><label>Data</label><input type="date" id="f-data" value="${E(r.data)}"></div><div style="grid-column:span 2"><label>Produto</label><input id="f-produto" value="${E(r.produto)}"></div>
<div><label>Quantidade</label><input type="number" step="any" id="f-qtd" value="${E(r.qtd)}"></div><div><label>Valor total (R$)</label><input type="number" step="0.01" id="f-valor" oninput="split(2)" value="${E(r.valor||'')}"></div>
<div><label>Forma de pagamento</label><select id="f-forma" onchange="bol()">${FORMAS.map(f=>`<option ${f.nome==r.forma?'selected':''}>${E(f.nome)}</option>`).join('')}</select></div>
<div id="d-v1" class="hide"><label>Valor nesta forma (R$)</label><input type="number" step="0.01" id="f-valor1" oninput="split(1)" value="${r.forma2?(r.valor-r.valor2).toFixed(2):''}"></div>
<div id="d-f2" class="hide"><label>2ª forma de pagamento</label><select id="f-forma2" onchange="bol()">${FORMAS.map(f=>`<option ${f.nome==r.forma2?'selected':''}>${E(f.nome)}</option>`).join('')}</select></div>
<div id="d-v2" class="hide"><label>Valor na 2ª forma (R$)</label><input type="number" step="0.01" id="f-valor2" oninput="split(2)" value="${E(r.valor2||'')}"></div>
<div style="align-self:end"><button type="button" class="btn s o" id="f-div" onclick="dividir()"></button></div><div class="err hide" id="d-w" style="grid-column:span 2"></div>
<div class="b"><label>Situação do boleto</label><select id="f-status"><option ${r.status=='Em análise'?'selected':''}>Em análise</option><option ${r.status=='Concluído'?'selected':''}>Concluído</option></select></div>
<div class="b"><label>Devolução → saldo MP (R$)</label><div style="display:flex;gap:6px"><input type="number" step="0.01" id="f-devolucao" value="${E(r.devolucao||'')}"><button class="btn s o" title="Devolver o valor pago no boleto" onclick="devTotal()">Total</button></div></div>
<div><label>Setor responsável</label><select id="f-setor"><option value="">Selecione...</option>${SETORES.map(x=>`<option ${x==r.setor?'selected':''}>${E(x)}</option>`).join('')}</select></div><div><label>Nº da nota fiscal</label><input id="f-nf" value="${E(r.nf)}"></div><div style="grid-column:span 2"><label>Observação</label><input id="f-obs" value="${E(r.obs)}"></div></div><div style="margin:14px 0"><label>Notas fiscais (PDF, XML, PNG, JPG - até 20 MB cada)</label><div id="fl">${EDIT?(NOTAS[EDIT]||[]).map(n=>`<div><a href="/compras/api/nota/${n.id}" target="_blank">${E(n.nome)}</a>${ME.role=='admin'?` <button class="btn s o" onclick="delNota(${n.id})">remover</button>`:''}</div>`).join(''):''}</div><input type="file" id="f-files" multiple accept=".pdf,.xml,.png,.jpg,.jpeg"></div><div class="err" id="fe"></div>
<button class="btn" onclick="salvar()">Salvar</button> <button class="btn o" onclick="$('#fm').innerHTML=''">Cancelar</button></div>`;SPL=!!r.forma2;aplicaSplit();$('#f-produto').focus()}
document.addEventListener('keydown',e=>{if(e.key=='Escape'&&$('#fm'))$('#fm').innerHTML=''});
function bol(){const t=i=>tpB($(i).value);document.querySelectorAll('.b').forEach(e=>e.classList.toggle('hide',!(t('#f-forma')||(SPL&&t('#f-forma2')))))}
function aplicaSplit(){['d-v1','d-f2','d-v2'].forEach(i=>$('#'+i).classList.toggle('hide',!SPL));$('#f-div').textContent=SPL?'Remover divisão':'+ Dividir pagamento';if(!SPL)$('#d-w').classList.add('hide');bol()}
function dividir(){SPL=!SPL;if(SPL){const o=FORMAS.find(f=>f.nome!=$('#f-forma').value);if(o&&$('#f-forma2').value==$('#f-forma').value)$('#f-forma2').value=o.nome}else{$('#f-valor1').value=$('#f-valor2').value=''}aplicaSplit();split(2)}
function split(k){if(!SPL)return;const t=+$('#f-valor').value||0,a=$('#f-valor1'),b=$('#f-valor2'),r2=n=>Math.round(n*100)/100;if(k==1)b.value=r2(t-(+a.value||0));else a.value=r2(t-(+b.value||0));
 const w=$('#d-w'),ruim=+a.value<0||+b.value<0;w.textContent=ruim?'Os valores não podem passar do total ('+R(t)+')':'';w.classList.toggle('hide',!ruim)}
function devTotal(){const v=+$('#f-valor').value||0,v2=SPL?+$('#f-valor2').value||0:0;$('#f-devolucao').value=Math.round(((tpB($('#f-forma').value)?v-v2:0)+(SPL&&tpB($('#f-forma2').value)?v2:0))*100)/100}
async function salvar(){document.querySelectorAll('#fm .btn').forEach(x=>x.disabled=true);const b={};['data','produto','qtd','valor','forma','status','setor','devolucao','obs','nf'].forEach(k=>b[k]=$('#f-'+k).value);b.forma2=SPL?$('#f-forma2').value:'';b.valor2=SPL?$('#f-valor2').value:'';
try{const j=await api('compras'+(EDIT?'/'+EDIT:''),EDIT?'PUT':'POST',b);EDIT=EDIT||j.id;
for(const f of $('#f-files').files){const r=await fetch('/compras/api/notas/'+EDIT+'?nome='+encodeURIComponent(f.name),{method:'POST',body:f});if(!r.ok)throw new Error((await r.json()).erro)}
$('#fm').innerHTML='';EDIT=null;await load()}catch(e){if($('#fe'))$('#fe').textContent=e.message;document.querySelectorAll('#fm .btn').forEach(x=>x.disabled=false)}}
async function delNota(i){if(confirm('Remover este arquivo?')){await api('nota/'+i,'DELETE');await load();abrirForm(EDIT)}}
async function cfg(){const j=await api('compras');SETORES=j.setores;FORMAS=j.formas;const TP={comum:'comum',boleto:'boleto (situação + devolução)',saldo:'saldo Mercado Pago'};
$('#m').innerHTML=`<div class="hero"><div><h1>Cadastros</h1><p>Setores e formas de pagamento</p></div></div><div class="err" id="ce"></div><div class="gr" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">
<div class="card"><h3>Setores</h3><div class="bar"><input id="cs" placeholder="Novo setor" onkeydown="if(event.key=='Enter')addCfg('setores')"><button class="btn" onclick="addCfg('setores')">Adicionar</button></div>${SETORES.map((x,i)=>`<div style="padding:6px 0;border-bottom:1px solid var(--l)">${E(x)} <button class="btn s o" style="float:right" onclick="delCfg('setores',${i})">Excluir</button></div>`).join('')}</div>
<div class="card"><h3>Formas de pagamento</h3><div class="bar"><input id="cf" placeholder="Nova forma" onkeydown="if(event.key=='Enter')addCfg('formas')"><select id="ct"><option value="comum">Comum</option><option value="boleto">Boleto (situação + devolução)</option><option value="saldo">Saldo Mercado Pago (desconta do saldo)</option></select><button class="btn" onclick="addCfg('formas')">Adicionar</button></div>${FORMAS.map((x,i)=>`<div style="padding:6px 0;border-bottom:1px solid var(--l)">${E(x.nome)} <small>(${TP[x.tipo]})</small> <button class="btn s o" style="float:right" onclick="delCfg('formas',${i})">Excluir</button></div>`).join('')}</div></div>`}
async function addCfg(t){try{await api(t,'POST',t=='setores'?{nome:$('#cs').value}:{nome:$('#cf').value,tipo:$('#ct').value});cfg()}catch(e){$('#ce').textContent=e.message}}
async function delCfg(t,i){const n=t=='setores'?SETORES[i]:FORMAS[i].nome;if(!confirm('Excluir "'+n+'"?'))return;try{await api(t+'/'+encodeURIComponent(n),'DELETE');cfg()}catch(e){$('#ce').textContent=e.message}}
async function del(i){if(confirm('Excluir esta compra?')){await api('compras/'+i,'DELETE');load()}}
const tpB=n=>(FORMAS.find(f=>f.nome==n)||{}).tipo=='boleto',isBol=r=>tpB(r.forma)||tpB(r.forma2),bolVal=r=>Math.round(((tpB(r.forma)?r.valor-(r.valor2||0):0)+(tpB(r.forma2)?r.valor2||0:0))*100)/100,
pagTxt=r=>r.forma2?E(r.forma)+' '+R(r.valor-r.valor2)+'<br>+ '+E(r.forma2)+' '+R(r.valor2):E(r.forma);
const devCell=r=>!r.devolucao?'':r.status=='Concluído'?`<span class="tag ok">Devolvido</span><br>${R(r.devolucao)} → saldo MP`:`<span class="tag an">Aguardando boleto</span><br>${R(r.devolucao)} <small>(entra no saldo quando o boleto for Concluído)</small>`;
const btnDev=r=>isBol(r)?(r.devolucao?`<button class="btn s o" onclick="devolver(${r.id},1)">Desfazer devolução</button>`:`<button class="btn s o" onclick="devolver(${r.id})">Devolver tudo</button>`):'';
async function devolver(id,desfazer){const r=DATA.find(x=>x.id==id);if(!desfazer&&!confirm('Devolver o valor do boleto ('+R(bolVal(r))+') de "'+r.produto+'"?'+(r.status=='Concluído'?' O valor volta ao saldo Mercado Pago.':' O valor entra no saldo quando o boleto for marcado como Concluído.')))return;try{await api('devolver/'+id,'POST',{desfazer:desfazer?1:0});load()}catch(e){alert(e.message)}}
new MutationObserver(()=>document.querySelectorAll('input:not([autocomplete]),textarea:not([autocomplete])').forEach(e=>e.setAttribute('autocomplete','off'))).observe(document.body,{childList:true,subtree:true});
boot()""" + '</script></body></html>')
