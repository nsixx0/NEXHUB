"""Aplica a sincronização da planilha no wms.py e nexlog.py. Rode na pasta do NexLog: python instalar.py"""
import shutil, sys

MUDANCAS = {
 "wms.py": [
  ("import seguranca\n", "import seguranca, planilha\n"),
  ("    os.makedirs(ANEXOS, exist_ok=True)\n    c.commit()\n", "    os.makedirs(ANEXOS, exist_ok=True)\n    planilha.init(c)\n    c.commit()\n"),
  ('ctype="text/html")\n', 'ctype="text/html")\n    if sub.startswith("/api/planilha"): return planilha.handle(h, c, m, sub, u, adm)\n'),
  ("{id:'backup',t:'Backup',ic:'modelos'},", "{id:'planilha',t:'Planilha',ic:'csv'},{id:'backup',t:'Backup',ic:'modelos'},"),
  ("cad,modelos,backup})[v]", "cad,modelos,backup,planilha})[v]"),
  ('JS_COMUM + r"""const $', 'JS_COMUM + planilha.JS + r"""const $')],
 "nexlog.py": [
  ("import wms, compras, seguranca\n", "import wms, compras, seguranca, planilha\n"),
  ('"wms_notas", "wms_config")', '"wms_notas", "wms_config", "wms_sync")'),
  ("restaurar(); init(); fazer_backup()\n", "restaurar(); init(); fazer_backup()\n    planilha.iniciar(db, fazer_backup, audit, BACKUP)\n")]}

novos = {}
for arq, lista in MUDANCAS.items():
    s = open(arq, encoding="utf-8", newline="").read(); crlf = "\r\n" in s; s = s.replace("\r\n", "\n")
    if lista[0][1] in s: sys.exit(f"{arq}: já parece instalado. Nada foi alterado.")
    for velho, novo in lista:
        if s.count(velho) != 1: sys.exit(f"{arq}: trecho não encontrado: {velho!r}. Nada foi alterado.")
        s = s.replace(velho, novo)
    compile(s, arq, "exec")
    novos[arq] = s.replace("\n", "\r\n") if crlf else s
for arq, s in novos.items():
    shutil.copy2(arq, arq + ".bak")
    open(arq, "w", encoding="utf-8", newline="").write(s)
print("Instalado. Reinicie o NexLog. (originais salvos como .bak)")
