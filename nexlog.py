#!/usr/bin/env python3
"""NexLog Hub - login único + aplicativos (Compras e Estoque). Sem dependências: python nexlog.py
Acesso na rede: http://NOME-DO-PC:8080  |  Banco: nexlog.db (backup automático na pasta 'backup')."""
import shutil, threading, sqlite3, json, hashlib, hmac, secrets, os, time, socket, sys, ssl, traceback
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie
import wms, compras, seguranca
from tema import CSS, LOGO

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "nexlog.db")
ANEXOS = os.path.join(HERE, "anexos")
# Pasta de backup: troque aqui ou defina a variável NEXLOG_BACKUP. O ideal é outro disco/PC.
BACKUP = os.environ.get("NEXLOG_BACKUP") or os.path.join(HERE, "backup")
LOCK = threading.Lock()
FALHAS = {}  # ("u", login) / ("i", ip) -> horários das tentativas erradas
MAX_POR_LOGIN, MAX_POR_IP, JANELA = 5, 20, 300  # tentativas erradas permitidas / janela em segundos
MAX_JSON = 1024 * 1024
SESSAO_SEG = 12 * 3600
HOST = os.environ.get("NEXLOG_HOST") or "0.0.0.0"  # ex.: 127.0.0.1 (só este PC) ou o IP da VPN
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
wms.ANEXOS = os.path.join(ANEXOS, "estoque")
compras.BASE = HERE
compras.ANEXOS = os.path.join(ANEXOS, "compras")
# Para incluir um novo aplicativo no hub, basta registrar aqui (módulo com init() e handle()).
APPS = {"compras": {"nome": "Compras Mercado Livre", "desc": "Lançamento das compras da empresa, notas fiscais e saldo Mercado Pago", "url": "/compras/", "mod": compras},
        "estoque": {"nome": "Estoque", "desc": "Entradas, saídas, validade, notas fiscais e reposição", "url": "/estoque/", "mod": wms}}


def db():
    c = sqlite3.connect(DB, timeout=15); c.row_factory = sqlite3.Row; return c

def hp(pw, salt): return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200000).hex()

def th(token):
    """Só o hash da sessão fica no banco: quem ler o nexlog.db não consegue usar as sessões ativas."""
    return hashlib.sha256(token.encode()).hexdigest()

DUMMY_SALT = secrets.token_hex(8)  # gasta o mesmo tempo mesmo quando o usuário não existe (evita descobrir logins pelo tempo de resposta)

def audit(usuario, ip, evento):
    try:
        c = db(); c.execute("INSERT INTO auditoria(quando,usuario,ip,evento) VALUES(datetime('now','localtime'),?,?,?)", (usuario, ip, evento))
        c.execute("DELETE FROM auditoria WHERE id < (SELECT MAX(id) FROM auditoria) - 20000"); c.commit(); c.close()
    except sqlite3.Error as e: print("ATENÇÃO: falha ao gravar auditoria:", e)

def set_pw(c, uid, pw, must):
    s = secrets.token_hex(8)
    c.execute("UPDATE users SET salt=?,hash=?,must_change=? WHERE id=?", (s, hp(pw, s), must, uid))

def papel(c, u, app):
    if u["is_admin"]: return "admin"
    r = c.execute("SELECT papel FROM app_perm WHERE user_id=? AND app=?", (u["id"], app)).fetchone()
    return r[0] if r else None

def set_apps(c, uid, apps):
    c.execute("DELETE FROM app_perm WHERE user_id=?", (uid,))
    for a, p in (apps or {}).items():
        if a in APPS and p in ("user", "admin"): c.execute("INSERT INTO app_perm(user_id,app,papel) VALUES(?,?,?)", (uid, a, p))


# ---------- backup / restauração ----------
def contagem(path):
    if not os.path.exists(path): return -1
    try:
        c = sqlite3.connect(path)
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok": return -1
        n = 0
        for t in ("users", "cmp_compras", "wms_itens", "wms_mov"):
            try: n += c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error: pass
        c.close(); return n
    except sqlite3.Error: return -1

def copiar_novos(origem, destino):
    for raiz, _, arqs in os.walk(origem):
        rel = os.path.relpath(raiz, origem); pasta = os.path.normpath(os.path.join(destino, rel)); os.makedirs(pasta, exist_ok=True)
        for f in arqs:
            if not os.path.exists(os.path.join(pasta, f)): shutil.copy2(os.path.join(raiz, f), pasta)

def restaurar():
    """A cada inicialização: se o banco sumiu, está corrompido ou tem menos dados que o backup, restaura do backup."""
    bk = os.path.join(BACKUP, "nexlog.db")
    if contagem(bk) > contagem(DB):
        if os.path.exists(DB): shutil.copyfile(DB, DB + ".antes-restauracao")
        shutil.copyfile(bk, DB); print("*** Banco restaurado a partir da pasta de backup ***")
    if os.path.isdir(os.path.join(BACKUP, "anexos")): copiar_novos(os.path.join(BACKUP, "anexos"), ANEXOS)

def fazer_backup():
    """Após CADA alteração: espelho do banco + cópia diária (guarda 30 dias) + anexos."""
    try:
        with LOCK:
            os.makedirs(BACKUP, exist_ok=True); tmp = os.path.join(BACKUP, "nexlog.db.tmp")
            for x in (tmp, tmp + "-journal"):
                if os.path.exists(x): os.remove(x)
            src = sqlite3.connect(DB); dst = sqlite3.connect(tmp); src.backup(dst); dst.close(); src.close()
            os.replace(tmp, os.path.join(BACKUP, "nexlog.db"))
            shutil.copyfile(os.path.join(BACKUP, "nexlog.db"), os.path.join(BACKUP, "nexlog_" + time.strftime("%Y-%m-%d") + ".db"))
            for f in sorted(x for x in os.listdir(BACKUP) if x.startswith("nexlog_"))[:-30]: os.remove(os.path.join(BACKUP, f))
            if os.path.isdir(ANEXOS): copiar_novos(ANEXOS, os.path.join(BACKUP, "anexos"))
    except Exception as e: print("ATENÇÃO: falha no backup:", e)

def ip_local():
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); sk.connect(("10.255.255.255", 1)); ip = sk.getsockname()[0]; sk.close(); return ip
    except OSError: return socket.gethostbyname(socket.gethostname())


def init():
    c = db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, nome TEXT, salt TEXT, hash TEXT,
      is_admin INTEGER DEFAULT 0, must_change INTEGER DEFAULT 1, ativo INTEGER DEFAULT 1);
    CREATE TABLE IF NOT EXISTS app_perm(user_id INTEGER, app TEXT, papel TEXT DEFAULT 'user', PRIMARY KEY(user_id, app));
    CREATE TABLE IF NOT EXISTS sessoes(token TEXT PRIMARY KEY, user_id INTEGER, expira REAL);
    CREATE TABLE IF NOT EXISTS auditoria(id INTEGER PRIMARY KEY, quando TEXT, usuario TEXT, ip TEXT, evento TEXT);""")
    c.execute("DELETE FROM sessoes WHERE length(token)!=64")  # sessões antigas (token em texto puro) deixam de valer
    os.makedirs(ANEXOS, exist_ok=True)
    for a in APPS.values(): a["mod"].init(c)
    if not c.execute("SELECT 1 FROM users").fetchone():
        pw = secrets.token_urlsafe(6)
        uid = c.execute("INSERT INTO users(username,nome,is_admin) VALUES('admin','Administrador',1)").lastrowid
        set_pw(c, uid, pw, 1)
        print(f"\n*** PRIMEIRO ACESSO -> usuário: admin | senha temporária: {pw} ***\n")
    c.commit(); c.close()


class H(BaseHTTPRequestHandler):
    timeout = 30            # conexão parada/lenta é derrubada (protege contra travar o servidor)
    server_version = "NexLog"
    sys_version = ""

    def log_message(self, *a): pass

    def tls(self): return isinstance(self.connection, ssl.SSLSocket)

    def ip(self): return self.client_address[0]

    def cab_seguros(self, ctype):
        h = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
             "Permissions-Policy": "camera=(), microphone=(), geolocation=()", "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin"}
        if ctype.startswith("text/html"): h["Content-Security-Policy"] = CSP
        if self.tls(): h["Strict-Transport-Security"] = "max-age=31536000"
        return h

    def cookie(self, valor, maxage):
        return f"nx={valor}; HttpOnly; Path=/; SameSite=Strict; Max-Age={maxage}" + ("; Secure" if self.tls() else "")

    def bloqueado(self, lg, ip, agora):
        if len(FALHAS) > 10000:
            for k in [k for k, v in FALHAS.items() if not any(agora - t < JANELA for t in v)]: FALHAS.pop(k, None)
        for k, mx in ((("u", lg), MAX_POR_LOGIN), (("i", ip), MAX_POR_IP)):
            FALHAS[k] = [t for t in FALHAS.get(k, []) if agora - t < JANELA]
            if len(FALHAS[k]) >= mx: return True
        return False

    def falhou(self, lg, ip, agora):
        for k in (("u", lg), ("i", ip)): FALHAS.setdefault(k, []).append(agora)

    def send(self, obj, code=200, ctype="application/json", extra=None):
        if getattr(self, "_mut", False): self._mut = False; fazer_backup()
        b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        if ctype.startswith(("text/", "application/json")): ctype += "; charset=utf-8"
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        for k, v in self.cab_seguros(ctype).items(): self.send_header(k, v)
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)

    def redirect(self, url): return self.send(b"", 302, "text/plain", {"Location": url})

    def body(self):
        try: n = int(self.headers.get("Content-Length") or 0)
        except ValueError: raise ValueError("Requisição inválida")
        if n < 0 or n > MAX_JSON: raise ValueError("Requisição grande demais")
        try: d = json.loads(self.rfile.read(n) or b"{}")
        except ValueError: raise ValueError("JSON inválido")
        if not isinstance(d, dict): raise ValueError("JSON inválido")
        return d

    def token(self):
        t = SimpleCookie(self.headers.get("Cookie", "")).get("nx"); return t.value if t else None

    def user(self):
        t = self.token()
        if not t: return None
        c = db()
        u = c.execute("SELECT u.* FROM sessoes s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expira>? AND u.ativo=1", (th(t), time.time())).fetchone()
        c.close(); return u

    def do_GET(self): self.route("GET")
    def do_POST(self): self.route("POST")
    def do_PUT(self): self.route("PUT")
    def do_DELETE(self): self.route("DELETE")

    def route(self, m):
        try:
            if not seguranca.origem_ok(self): return self.send({"erro": "Origem não permitida"}, 403)
            self.rota(m)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, ssl.SSLError): pass
        except ValueError as e:
            try: self.send({"erro": str(e) or "Dados inválidos"}, 400)
            except Exception: pass
        except Exception:
            print("ERRO em", m, self.path.split("?")[0], "-", time.strftime("%Y-%m-%d %H:%M:%S")); traceback.print_exc()
            try: self.send({"erro": "Erro interno. Tente de novo; se continuar, avise o administrador."}, 500)  # detalhes só no nexlog.log
            except Exception: pass

    def rota(self, m):
        p = self.path.split("?")[0]
        if m == "GET" and p == "/": return self.send(PAGE.encode(), ctype="text/html")
        if m == "GET" and p == "/logo.png":
            f = os.path.join(HERE, "logo.png")
            return self.send(open(f, "rb").read() if os.path.exists(f) else LOGO, ctype="image/png")
        if p == "/api/login" and m == "POST":
            d = self.body(); lg = str(d.get("username") or "").strip().lower()[:80]; ip = self.ip(); agora = time.time()
            if self.bloqueado(lg, ip, agora):
                audit(lg, ip, "login bloqueado (muitas tentativas)"); return self.send({"erro": "Muitas tentativas. Aguarde alguns minutos."}, 429)
            c = db(); u = c.execute("SELECT * FROM users WHERE username=? AND ativo=1", (lg,)).fetchone()
            calc = hp(str(d.get("password") or "")[:200], u["salt"] if u else DUMMY_SALT)
            if not u or not hmac.compare_digest(calc, u["hash"]):
                c.close(); self.falhou(lg, ip, agora); audit(lg, ip, "login falhou"); return self.send({"erro": "Usuário ou senha inválidos"}, 401)
            FALHAS.pop(("u", lg), None); t = secrets.token_hex(32)
            c.execute("DELETE FROM sessoes WHERE expira<?", (agora,)); c.execute("INSERT INTO sessoes VALUES(?,?,?)", (th(t), u["id"], agora + SESSAO_SEG))
            c.commit(); c.close(); audit(lg, ip, "login ok")
            return self.send({"ok": 1}, extra={"Set-Cookie": self.cookie(t, SESSAO_SEG)})
        u = self.user()
        for k, a in APPS.items():
            base = a["url"].rstrip("/")
            if p == base: return self.redirect(a["url"])
            if p.startswith(base + "/"): return self.app(m, k, a, p[len(base):], u)
        if not u: return self.send({"erro": "Não autenticado"}, 401)
        if p == "/api/logout":
            c = db(); c.execute("DELETE FROM sessoes WHERE token=?", (th(self.token()),)); c.commit(); c.close(); audit(u["username"], self.ip(), "logout")
            return self.send({"ok": 1}, extra={"Set-Cookie": self.cookie("", 0)})
        c = db()
        try:
            if p == "/api/me":
                apps = [{"id": k, "nome": a["nome"], "desc": a["desc"], "url": a["url"], "papel": papel(c, u, k)} for k, a in APPS.items() if papel(c, u, k)]
                return self.send({"username": u["username"], "nome": u["nome"], "is_admin": u["is_admin"], "must_change": u["must_change"], "apps": apps})
            self._mut = m != "GET"
            if p == "/api/password" and m == "POST":
                if not u["must_change"]: return self.send({"erro": "Para trocar a senha novamente, contate o administrador."}, 403)
                pw = self.body().get("password", ""); seguranca.senha_valida(pw, u["username"])
                set_pw(c, u["id"], pw, 0); c.execute("DELETE FROM sessoes WHERE user_id=? AND token!=?", (u["id"], th(self.token()))); c.commit()
                audit(u["username"], self.ip(), "senha definida pelo próprio usuário"); return self.send({"ok": 1})
            if u["must_change"]: return self.send({"erro": "Troque a senha primeiro"}, 403)
            if p.startswith("/api/users"):
                if not u["is_admin"]: return self.send({"erro": "Somente administrador"}, 403)
                return self.usuarios(c, m, p, u)
            self.send({"erro": "Não encontrado"}, 404)
        except ValueError as e: self.send({"erro": str(e)}, 400)
        finally: c.close()

    def app(self, m, k, a, sub, u):
        api = sub.startswith("/api/")
        if not u or u["must_change"]: return self.send({"erro": "Não autenticado"}, 401) if api else self.redirect("/")
        c = db()
        try:
            pp = papel(c, u, k)
            if not pp: return self.send({"erro": "Sem permissão para este aplicativo"}, 403) if api else self.redirect("/")
            self._mut = m != "GET"
            a["mod"].handle(self, c, m, sub, u, pp)
        except ValueError as e: self.send({"erro": str(e) or "Dados inválidos"}, 400)
        except (KeyError, TypeError): self.send({"erro": "Dados inválidos"}, 400)
        finally: c.close()

    def usuarios(self, c, m, p, u):
        if m == "GET":
            us = []
            for r in c.execute("SELECT id,username,nome,is_admin,must_change,ativo FROM users ORDER BY nome"):
                d = dict(r); d["apps"] = {x[0]: x[1] for x in c.execute("SELECT app,papel FROM app_perm WHERE user_id=?", (r["id"],))}; us.append(d)
            return self.send({"users": us, "apps": [{"id": k, "nome": a["nome"]} for k, a in APPS.items()]})
        d = self.body()
        if m == "POST":
            lg, nome, pw = (d.get("username") or "").strip().lower(), (d.get("nome") or "").strip(), d.get("password") or ""
            if not lg or not nome: return self.send({"erro": "Informe nome e login"}, 400)
            if len(lg) > 60 or len(nome) > 120: return self.send({"erro": "Nome ou login muito longo"}, 400)
            seguranca.senha_valida(pw, lg)
            try: uid = c.execute("INSERT INTO users(username,nome,is_admin) VALUES(?,?,?)", (lg, nome, 1 if d.get("is_admin") else 0)).lastrowid
            except sqlite3.IntegrityError: return self.send({"erro": "Usuário já existe"}, 400)
            set_pw(c, uid, pw, 1); set_apps(c, uid, d.get("apps")); c.commit()
            audit(u["username"], self.ip(), f"criou o usuário {lg}"); return self.send({"ok": 1})
        i = int(p.split("/")[-1])
        if m == "PUT":
            eu = i == u["id"]
            if eu and (d.get("ativo") == 0 or d.get("is_admin") == 0): return self.send({"erro": "Você não pode desativar nem rebaixar a si mesmo"}, 400)
            if d.get("password"):
                alvo = c.execute("SELECT username FROM users WHERE id=?", (i,)).fetchone()
                seguranca.senha_valida(d["password"], alvo[0] if alvo else "")
                set_pw(c, i, d["password"], 1)
            if "ativo" in d: c.execute("UPDATE users SET ativo=? WHERE id=?", (int(d["ativo"]), i))
            if "is_admin" in d: c.execute("UPDATE users SET is_admin=? WHERE id=?", (int(d["is_admin"]), i))
            if "apps" in d: set_apps(c, i, d["apps"])
            if d.get("ativo") == 0 or d.get("password"): c.execute("DELETE FROM sessoes WHERE user_id=?", (i,))
            c.commit(); audit(u["username"], self.ip(), f"alterou o usuário id {i}: " + ", ".join(k for k in ("password", "ativo", "is_admin", "apps") if k in d))
            return self.send({"ok": 1})
        self.send({"erro": "Não encontrado"}, 404)


PAGE = ('<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>NexLog</title><style>' + CSS + '</style></head><body><div id="app"></div><script>' + r"""
const $=s=>document.querySelector(s),E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let ME;async function api(p,m='GET',b){const r=await fetch('/api/'+p,{method:m,headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});const j=await r.json();if(!r.ok){const e=new Error(j.erro||'Erro');e.status=r.status;throw e}return j}
const TOPO='<div class="top">NexLog — Hub de aplicativos</div>',hero=(t,s)=>`<div class="hero"><div><h1>${t}</h1><p>${s}</p></div></div>`;
function loginView(msg=''){$('#app').innerHTML=TOPO+`<div class="login card"><h2 style="color:var(--g)">Entrar</h2><label>Usuário</label><input id="u" autocomplete="username"><br><br><label>Senha</label><input id="p" type="password" autocomplete="current-password"><div class="err">${E(msg)}</div>
<button class="btn" style="width:100%" onclick="doLogin()">Entrar</button><p style="font-size:13px">Sem acesso ou esqueceu a senha? Fale com o administrador.</p></div>`;$('#p').onkeydown=e=>{if(e.key=='Enter')doLogin()};$('#u').focus()}
async function doLogin(){try{await api('login','POST',{username:$('#u').value,password:$('#p').value});boot()}catch(e){loginView(e.message)}}
function pwView(msg=''){$('#app').innerHTML=TOPO+`<div class="login card"><h2 style="color:var(--g)">Defina sua senha</h2><p>Este é seu primeiro acesso. Escolha uma senha nova (mín. 6 caracteres). Depois disso, só o administrador poderá redefini-la.</p>
<input id="n1" type="password" placeholder="Nova senha"><br><br><input id="n2" type="password" placeholder="Repita a senha"><div class="err">${E(msg)}</div><button class="btn" style="width:100%" onclick="doPw()">Salvar</button></div>`}
async function doPw(){if($('#n1').value!=$('#n2').value)return pwView('As senhas não coincidem');try{await api('password','POST',{password:$('#n1').value});boot()}catch(e){pwView(e.message)}}
async function boot(){try{ME=await api('me')}catch{return loginView()}if(ME.must_change)return pwView();hub()}
function shell(inner,ativo){$('#app').innerHTML=TOPO+`<div class="nav"><img src="/logo.png" class="logo" alt="" onerror="this.style.display='none'"><button class="btn ${ativo=='hub'?'on':''}" onclick="hub()">Aplicativos</button>${ME.is_admin?`<button class="btn ${ativo=='users'?'on':''}" onclick="usersView()">Usuários</button>`:''}<span class="sp"></span><span>${E(ME.nome)}</span><button class="btn" onclick="sair()">Sair</button></div><main>${inner}</main>`}
async function sair(){await api('logout','POST');loginView()}
function hub(){shell(hero('Olá, '+E(ME.nome.split(' ')[0]),'Escolha o aplicativo que deseja abrir')+(ME.apps.length?`<div class="apps">${ME.apps.map(a=>`<div class="card"><h3>${E(a.nome)}</h3><p>${E(a.desc)}</p><a class="btn" href="${a.url}">Abrir</a> <span class="tag an">${a.papel=='admin'?'Administrador':'Operador'}</span></div>`).join('')}</div>`:'<div class="card">Você ainda não tem acesso a nenhum aplicativo. Peça ao administrador para liberar.</div>'),'hub')}
async function usersView(){const j=await api('users');const sel=(at,v)=>`<select ${at}><option value="">Sem acesso</option><option value="user" ${v=='user'?'selected':''}>Operador</option><option value="admin" ${v=='admin'?'selected':''}>Administrador</option></select>`;
shell(hero('Usuários','Cadastre pessoas e defina o acesso a cada aplicativo')+`<div class="card"><div class="gr"><div><label>Nome</label><input id="un"></div><div><label>Usuário (login)</label><input id="ul"></div><div><label>Senha temporária</label><input id="up"></div><div><label>Administrador geral</label><select id="ua"><option value="0">Não</option><option value="1">Sim (acessa tudo e gerencia usuários)</option></select></div>
${j.apps.map(a=>`<div><label>Acesso: ${E(a.nome)}</label>${sel('id="na-'+a.id+'"','')}</div>`).join('')}</div><div class="err" id="ue"></div><button class="btn" onclick="addU('${j.apps.map(a=>a.id).join(',')}')">Criar usuário</button></div>
<div class="card tw"><table><tr><th>Nome</th><th>Login</th><th>Admin geral</th>${j.apps.map(a=>`<th>${E(a.nome)}</th>`).join('')}<th>Situação</th><th></th></tr>${j.users.map(x=>`<tr><td>${E(x.nome)}</td><td>${E(x.username)}</td>
<td><select onchange="adm(${x.id},this.value)"><option value="0">Não</option><option value="1" ${x.is_admin?'selected':''}>Sim</option></select></td>${j.apps.map(a=>`<td>${sel(`data-u="${x.id}" data-a="${a.id}" onchange="perms(${x.id})"`,x.apps[a.id])}</td>`).join('')}
<td>${x.ativo?(x.must_change?'Aguardando 1º acesso':'Ativo'):'Desativado'}</td><td style="white-space:nowrap"><button class="btn s o" onclick="rp(${x.id})">Redefinir senha</button> <button class="btn s o" onclick="tg(${x.id},${x.ativo?0:1})">${x.ativo?'Desativar':'Ativar'}</button></td></tr>`).join('')}</table></div>`,'users')}
async function addU(ids){const apps={};ids.split(',').forEach(a=>{if($('#na-'+a).value)apps[a]=$('#na-'+a).value});try{await api('users','POST',{nome:$('#un').value,username:$('#ul').value,password:$('#up').value,is_admin:+$('#ua').value,apps});usersView()}catch(e){$('#ue').textContent=e.message}}
async function perms(id){const apps={};document.querySelectorAll(`select[data-u="${id}"]`).forEach(s=>{if(s.value)apps[s.dataset.a]=s.value});try{await api('users/'+id,'PUT',{apps})}catch(e){alert(e.message);usersView()}}
async function adm(id,v){try{await api('users/'+id,'PUT',{is_admin:+v})}catch(e){alert(e.message);usersView()}}
async function rp(id){const p=prompt('Nova senha temporária (a pessoa deverá trocá-la no próximo acesso):');if(p){try{await api('users/'+id,'PUT',{password:p});usersView()}catch(e){alert(e.message)}}}
async function tg(id,a){try{await api('users/'+id,'PUT',{ativo:a});usersView()}catch(e){alert(e.message)}}
new MutationObserver(()=>document.querySelectorAll('input:not([autocomplete]),textarea:not([autocomplete])').forEach(e=>e.setAttribute('autocomplete','off'))).observe(document.body,{childList:true,subtree:true});
boot()""" + '</script></body></html>')


class Servidor(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if isinstance(e, (ConnectionError, TimeoutError, ssl.SSLError)): return  # cliente caiu / handshake inválido: normal
        print("ERRO de conexão de", client_address[0]); traceback.print_exc()


def contexto_tls():
    """HTTPS: ativado automaticamente se existir certificado (pasta 'certificado' ou NEXLOG_CERT/NEXLOG_KEY)."""
    cert = os.environ.get("NEXLOG_CERT") or os.path.join(HERE, "certificado", "cert.pem")
    key = os.environ.get("NEXLOG_KEY") or os.path.join(HERE, "certificado", "key.pem")
    if not (os.path.exists(cert) and os.path.exists(key)): return None
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.minimum_version = ssl.TLSVersion.TLSv1_2; ctx.load_cert_chain(cert, key)
    except (ssl.SSLError, OSError) as e: raise SystemExit(f"Certificado HTTPS inválido ({e}). Corrija ou remova a pasta 'certificado'.")
    return ctx


def modo_oculto():
    """Rodando com pythonw (sem janela): não existe console, então a saída vai para nexlog.log."""
    if sys.stdout is not None and sys.stderr is not None: return
    log = open(os.path.join(HERE, "nexlog.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    print("\n=== Iniciado em", time.strftime("%Y-%m-%d %H:%M:%S"), "===")

def instancia_unica():
    """Impede abrir duas cópias (a segunda cairia na porta 8080 e brigaria pelo banco)."""
    global _TRAVA
    _TRAVA = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try: _TRAVA.bind(("127.0.0.1", 47831))
    except OSError: raise SystemExit("O NexLog já está em execução.")


if __name__ == "__main__":
    modo_oculto(); instancia_unica()
    with open(os.path.join(HERE, "nexlog.pid"), "w") as fh: fh.write(str(os.getpid()))
    restaurar(); init(); fazer_backup()
    nome, ip = socket.gethostname(), ip_local()
    ctx = contexto_tls(); esq = "https" if ctx else "http"; padrao, alt = (443, 8443) if ctx else (80, 8080)
    portas = (int(os.environ["NEXLOG_PORTA"]),) if os.environ.get("NEXLOG_PORTA") else (padrao, alt)
    for porta in portas:
        try: srv = Servidor((HOST, porta), H); break
        except OSError: continue
    else: raise SystemExit("Não foi possível abrir as portas (já em uso?)")
    if ctx: srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)  # handshake feito na thread do cliente
    suf = "" if porta == padrao else f":{porta}"
    with open(os.path.join(HERE, "NexLog.url"), "w") as fh: fh.write(f"[InternetShortcut]\nURL={esq}://{nome}{suf}/\n")
    print(f"Servidor no ar! ({'HTTPS' if ctx else 'HTTP SEM criptografia - veja o README para ativar HTTPS'})\n  Endereço fixo (use este): {esq}://{nome}{suf}/\n  Pelo IP atual:            {esq}://{ip}{suf}/\n  Escutando em: {HOST}\n  Backup em: {BACKUP}")
    sys.stdout.flush()
    srv.serve_forever()
