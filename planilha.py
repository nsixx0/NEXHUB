"""Sincroniza a planilha do almoxarifado (.xlsx) -> Estoque do NexLog. Somente leitura na planilha."""
import json, os, re, shutil, sqlite3, tempfile, threading, time, unicodedata, zipfile
import xml.etree.ElementTree as ET
from datetime import date, timedelta

CAMINHO = os.environ.get("NEXLOG_PLANILHA") or r"\\192.168.0.10\doc\Administrativo\CONTROLE_ALMOXERIFADO ATUAL.xlsx"
INTERVALO = 300
TRAVA = threading.Lock()
BACKUP = None
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def init(c):
    c.execute("CREATE TABLE IF NOT EXISTS wms_sync(chave TEXT PRIMARY KEY, n INTEGER)")


def norm(s):
    s = unicodedata.normalize("NFD", str(s if s is not None else ""))
    return " ".join("".join(x for x in s if not unicodedata.combining(x)).casefold().split())


# ---------- leitura do xlsx ----------
def ler(caminho):
    """{nome_da_aba: [(linha, {coluna: valor})]} a partir de uma cópia temporária."""
    fd, tmp = tempfile.mkstemp(suffix=".xlsx"); os.close(fd)
    try:
        shutil.copyfile(caminho, tmp)
        with zipfile.ZipFile(tmp) as z:
            ss = []
            if "xl/sharedStrings.xml" in z.namelist():
                ss = ["".join(t.text or "" for t in si.iter(NS + "t") ) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(NS + "si")]
            rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
            abas = {}
            for s in ET.fromstring(z.read("xl/workbook.xml")).iter(NS + "sheet"):
                nome = norm(s.get("name"))
                if nome not in ("entrada", "lancamentos", "estoque"): continue
                alvo = rels[s.get(RID)].lstrip("/")
                linhas = []
                for row in ET.fromstring(z.read(alvo if alvo.startswith("xl/") else "xl/" + alvo)).iter(NS + "row"):
                    d = {}
                    for cel in row.findall(NS + "c"):
                        col = re.match(r"[A-Z]+", cel.get("r")).group(0); t = cel.get("t"); v = cel.findtext(NS + "v")
                        if t == "s" and v is not None: v = ss[int(v)]
                        elif t == "inlineStr": v = "".join(x.text or "" for x in cel.iter(NS + "t"))
                        elif t == "e": v = None
                        elif t in (None, "n") and v is not None: v = float(v)
                        if v not in (None, ""): d[col] = v
                    if d: linhas.append((int(row.get("r")), d))
                abas[nome] = linhas
        return abas
    finally:
        os.remove(tmp)


def tabela(abas, aba, obrigatorias):
    """Acha o cabeçalho e devolve [(linha, {titulo_normalizado: valor})]."""
    if aba not in abas: raise ValueError(f"Aba não encontrada: {aba.upper()}")
    cab = None; out = []
    for n, d in abas[aba]:
        if cab is None:
            nomes = {col: norm(v) for col, v in d.items()}
            if all(o in nomes.values() for o in obrigatorias): cab = nomes
            continue
        out.append((n, {cab[col]: v for col, v in d.items() if col in cab}))
    if cab is None: raise ValueError(f"Cabeçalho não encontrado na aba {aba.upper()}: {', '.join(obrigatorias).upper()}")
    return out


def dia(v):
    if isinstance(v, float): return (date(1899, 12, 30) + timedelta(days=int(v))).isoformat()
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{2,4})", str(v or ""))
    if not m: raise ValueError("data ausente ou inválida")
    d, mes, a = map(int, m.groups())
    return date(a + 2000 if a < 100 else a, mes, d).isoformat()


def numero(v):
    if isinstance(v, float): return round(v, 4)
    try: return round(float(str(v).strip().replace(",", ".")), 4)
    except ValueError: raise ValueError("quantidade ausente ou inválida")


def txt(r, k):
    v = r.get(k, "")
    return str(int(v) if isinstance(v, float) and v.is_integer() else v).strip()


# ---------- sincronização ----------
def indice(pares):
    d = {}
    for nome, val in pares: d.setdefault(norm(nome), []).append(val)
    return d


def processar(c, abas):
    """Aplica na transação aberta (quem chama decide se grava ou desfaz)."""
    import wms, apelidos
    itens = indice((i["nome"], i) for i in wms.itens(c))
    setores = indice((r[0], r[0]) for r in c.execute("SELECT nome FROM wms_setores"))
    pend, avisos, retidos, linhas = [], [], set(), {}
    hoje = date.today().isoformat()

    def achar(nome):
        l = itens.get(norm(nome), []) or apelidos.buscar(c, nome)
        if len(l) != 1: raise ValueError(("produto não encontrado: " if not l else "produto duplicado no NexLog: ") + nome)
        return l[0]

    for aba, tipo in (("entrada", "entrada"), ("lancamentos", "saida")):
        cq = "qtd" if tipo == "entrada" else "quantidade"
        for n, r in tabela(abas, aba, ("data", "produto", cq)):
            nome = txt(r, "produto")
            if not nome: continue
            it = None
            try:
                it = achar(nome); data = dia(r.get("data")); qtd = numero(r.get(cq, ""))
                if qtd <= 0: raise ValueError("quantidade deve ser maior que zero")
                setor = ""
                if tipo == "saida":
                    s = setores.get(norm(txt(r, "setor")))
                    if not s: raise ValueError("setor não encontrado: " + (txt(r, "setor") or "(vazio)"))
                    setor = s[0]
                obs = txt(r, "observacoes") or txt(r, "observacao")
                chave = json.dumps([tipo, data, it["id"], qtd, setor], ensure_ascii=False)
                linhas.setdefault(chave, []).append((n, it, obs, txt(r, "responsavel"), txt(r, "transportadora")))
            except ValueError as e:
                pend.append(f"{aba.upper()} linha {n}: {e}")
                if it: retidos.add(it["id"])

    feitos = dict(c.execute("SELECT chave,n FROM wms_sync").fetchall())
    alterados, sobra = set(), {}
    for chave, n in feitos.items():
        falta = n - len(linhas.get(chave, []))
        if falta > 0:
            tipo, data, iid, qtd, setor = json.loads(chave)
            alterados.add((tipo, iid)); retidos.add(iid); sobra[chave] = len(linhas.get(chave, []))
            nome = c.execute("SELECT nome FROM wms_itens WHERE id=?", (iid,)).fetchone()
            avisos.append(f"Linha apagada ou alterada na planilha: {tipo} {wms.br(data)} · {nome[0] if nome else iid} · {wms.fq(qtd)} {setor} (confira no Histórico e clique em Aceitar)")

    novos = {"entrada": 0, "saida": 0}
    for chave in sorted(linhas, key=lambda k: (json.loads(k)[0] != "entrada", json.loads(k)[1])):
        tipo, data, iid, qtd, setor = json.loads(chave); l = linhas[chave]
        no_nex = c.execute("SELECT COUNT(*) FROM wms_mov WHERE tipo=? AND data=? AND item_id=? AND ROUND(qtd,4)=? AND setor=? AND inv=0",
                           (tipo, data, iid, qtd, setor)).fetchone()[0]
        coberto = max(no_nex, feitos.get(chave, 0))
        if len(l) <= coberto:
            if coberto and chave not in feitos: c.execute("INSERT OR REPLACE INTO wms_sync VALUES(?,?)", (chave, len(l)))
            continue
        if (tipo, iid) in alterados:
            retidos.add(iid)
            pend += [f"Linha {x[0]} ({tipo}): aguardando o aviso de alteração deste item" for x in l[coberto:]]
            continue
        for _, it, obs, resp, transp in l[coberto:]:
            val = ""
            if tipo == "entrada" and it["categoria"] == "consumivel" and it["validade_dias"]:
                val = (date.fromisoformat(data) + timedelta(days=it["validade_dias"])).isoformat()
            c.execute("INSERT INTO wms_mov(item_id,tipo,data,qtd,valor_unit,validade,setor,motivo,nf,fornecedor,usuario,criado_em,responsavel,transportadora) "
                      "VALUES(?,?,?,?,?,?,?,?,'','','Planilha',datetime('now','localtime'),?,?)",
                      (iid, tipo, data, qtd, it["custo"], val, setor, obs[:500], resp[:80], transp[:80]))
            novos[tipo] += 1
        c.execute("INSERT OR REPLACE INTO wms_sync VALUES(?,?)", (chave, len(l)))

    # saldo: a planilha manda
    alvo = {}
    for n, r in tabela(abas, "estoque", ("produto", "total disponivel")):
        nome = txt(r, "produto")
        if nome: alvo.setdefault(norm(nome), []).append((n, nome, r.get("total disponivel")))
    ajustes = []
    atual = {i["id"]: i for i in wms.itens(c)}
    for l in alvo.values():
        n, nome, v = l[0]
        try:
            it = atual[achar(nome)["id"]]
            if len(l) > 1: raise ValueError("produto repetido na aba ESTOQUE: " + nome)
            total = numero(v if v is not None else "")
            if total < 0: raise ValueError(f"saldo negativo na planilha: {nome} ({wms.fq(total)})")
        except ValueError as e:
            pend.append(f"ESTOQUE linha {n}: {e}"); continue
        dif = round(total - it["saldo"], 4)
        if not dif or it["id"] in retidos: continue
        tipo = "entrada" if dif > 0 else "saida"
        c.execute("INSERT INTO wms_mov(item_id,tipo,data,qtd,valor_unit,setor,motivo,usuario,criado_em,inv) "
                  "VALUES(?,?,?,?,?,?,?,'Planilha',datetime('now','localtime'),1)",
                  (it["id"], tipo, hoje, abs(dif), it["custo"], "Inventário" if dif < 0 else "",
                   f"Ajuste pela planilha (NexLog {wms.fq(it['saldo'])} → {wms.fq(total)})"))
        ajustes.append(f"{it['nome']}: {wms.fq(it['saldo'])} → {wms.fq(total)}")
    return {"entradas": novos["entrada"], "saidas": novos["saida"], "ajustes": ajustes, "pendencias": pend, "avisos": avisos, "sobra": sobra}


def estado(c):
    r = c.execute("SELECT valor FROM wms_config WHERE chave='planilha'").fetchone()
    return json.loads(r[0]) if r else {}


def guardar(c, e):
    c.execute("INSERT OR REPLACE INTO wms_config(chave,valor) VALUES('planilha',?)", (json.dumps(e, ensure_ascii=False),))


def assinatura():
    s = os.stat(CAMINHO)
    return [s.st_mtime, s.st_size]


def sincronizar(c, gravar):
    with TRAVA:
        sig = assinatura(); abas = ler(CAMINHO); c.commit()
        e = estado(c)
        if gravar and not e.get("ativa") and BACKUP:  # ponto de restauração antes da 1ª sincronização
            pasta = os.path.join(BACKUP, "desfazer"); os.makedirs(pasta, exist_ok=True)
            d = sqlite3.connect(os.path.join(pasta, time.strftime("antes_%Y%m%d_%H%M%S_estoque.db"))); c.backup(d); d.close()
        c.execute("BEGIN IMMEDIATE")
        try:
            rel = processar(c, abas); rel.pop("sobra")
            if gravar:
                guardar(c, {"ativa": True, "sig": sig, "quando": time.strftime("%d/%m/%Y %H:%M"), "relatorio": rel}); c.commit()
            else: c.rollback()
        except BaseException:
            c.rollback(); raise
        return rel


def iniciar(db, backup, audit, pasta_backup):
    """Thread de 5 em 5 min; só age depois da 1ª sincronização manual."""
    global BACKUP
    BACKUP = pasta_backup

    def ciclo():
        ultimo_erro = None
        while True:
            time.sleep(INTERVALO)
            try:
                c = db()
                try:
                    e = estado(c)
                    if not e.get("ativa") or e.get("sig") == assinatura(): continue
                    r = sincronizar(c, True)
                finally: c.close()
                if r["entradas"] or r["saidas"] or r["ajustes"]:
                    audit("Planilha", "", "sincronizou a planilha", "estoque", f"{r['entradas']} entrada(s), {r['saidas']} saída(s), {len(r['ajustes'])} ajuste(s)")
                backup(); ultimo_erro = None
            except Exception as ex:
                if str(ex) != ultimo_erro: print("ATENÇÃO: falha na planilha:", ex)
                ultimo_erro = str(ex)

    threading.Thread(target=ciclo, daemon=True).start()


def handle(h, c, m, sub, u, adm):
    if not adm: return h.send({"erro": "Somente o administrador"}, 403)
    if m == "GET": return h.send(dict(estado(c), caminho=CAMINHO))
    try:
        if sub.endswith("/aceitar"):
            with TRAVA:
                abas = ler(CAMINHO); c.commit()
                r = processar(c, abas); c.rollback()
                if r["sobra"]:
                    # ajusta só as marcas das linhas alteradas; as demais continuam (lançamento excluído não volta)
                    for chave, n in r["sobra"].items():
                        c.execute("UPDATE wms_sync SET n=? WHERE chave=?", (n, chave))
                    c.commit(); h.log(u, "estoque", "aceitou as alterações da planilha", "; ".join(r["avisos"]))
            return h.send({"ok": 1})
        gravar = sub.endswith("/sincronizar")
        r = sincronizar(c, gravar)
    except (OSError, zipfile.BadZipFile, ET.ParseError, KeyError) as ex:
        return h.send({"erro": f"Não foi possível ler a planilha: {ex}"}, 400)
    if gravar: h.log(u, "estoque", "sincronizou a planilha", f"{r['entradas']} entrada(s), {r['saidas']} saída(s), {len(r['ajustes'])} ajuste(s)")
    return h.send({"relatorio": r})


JS = r"""
async function planilha(){const j=await api('planilha');
$('#m').innerHTML=hero('Planilha','A planilha manda: o NexLog é ajustado para ficar igual')+`<div class="card"><p><b>Arquivo:</b> ${E(j.caminho)}<br><b>Automático:</b> ${j.ativa?'ligado (a cada 5 min)':'desligado até a primeira sincronização'}<br><b>Última:</b> ${E(j.quando||'nunca')}</p>
<button class="btn o" onclick="plan('previa')">Prévia</button> <button class="btn" onclick="plan('sincronizar')">Sincronizar agora</button><div class="err" id="fe"></div></div><div id="pr"></div>`;if(j.relatorio)planRel(j.relatorio,'Última sincronização')}
function planRel(r,t){const l=(n,a)=>a.length?`<h3>${n} (${a.length})</h3>${a.map(x=>`<div>${E(x)}</div>`).join('')}`:'';
$('#pr').innerHTML=`<div class="card"><h3>${t}</h3><p>${r.entradas} entrada(s), ${r.saidas} saída(s), ${r.ajustes.length} ajuste(s) de saldo</p>${l('Avisos',r.avisos)}${r.avisos.length?'<p><button class="btn s o" onclick="planAceitar()">Aceitar alterações</button></p>':''}${l('Pendências',r.pendencias)}${l('Ajustes de saldo',r.ajustes)}</div>`}
async function plan(a){$('#fe').textContent='Lendo a planilha...';try{const j=await api('planilha/'+a,'POST');if(a=='sincronizar')await planilha();else $('#fe').textContent='';planRel(j.relatorio,a=='previa'?'Prévia (nada foi gravado)':'Sincronizado')}catch(e){$('#fe').textContent=e.message}}
async function planAceitar(){if(!confirm('Os lançamentos antigos continuam no Histórico: exclua os errados antes. Aceitar?'))return;try{await api('planilha/aceitar','POST');plan('previa')}catch(e){$('#fe').textContent=e.message}}
"""
