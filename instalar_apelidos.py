"""Instala os apelidos da planilha no NexLog.
Rode DENTRO da pasta do NexLog:  py instalar_apelidos.py
Não altera nomes de itens nem a planilha. Cria cópias .bak antes de gravar."""
import os, shutil, sys, traceback

APELIDOS = r'''"""Apelidos: nomes usados na planilha ligados aos itens do NexLog (lista oculta).
Não altera nomes de itens. Roda ao iniciar (wms.init) e é idempotente."""
import unicodedata

# Itens essenciais que existem na planilha e não existiam no NexLog
NOVOS = ["Capa de Chuva", "Elástico", "Lanterna de Emergência", "Mexedor de Café"]

# Nome da planilha -> nome oficial do NexLog
MAPA = {
    "APAGADOR DE QUADRO BRANCO": "Apagador para Quadro Branco",
    "BORRACHAS": "Borracha Escolar/Escritório",
    "CAIXA 12 GRANDE LOGO COMUM": "Caixa de Papelão Nº 12 Grande (Com Logo Comum)",
    "CAIXA 12 GRANDE SEM LOGO": "Caixa de Papelão Nº 12 Grande (Sem Logo)",
    "CAIXA 4 PEQUENA LOGO": "Caixa de Papelão Nº 4 Pequena (Com Logo)",
    "CAIXA 6 PEQUENA LOGO COMUM": "Caixa de Papelão Nº 6 Pequena (Com Logo Comum)",
    "CAIXA 6 PEQUENA SEM LOGO": "Caixa de Papelão Nº 6 Pequena (Sem Logo)",
    "CAIXA ADES": "Caixa de Papelão Ades",
    "CAIXA DETERGENTE": "Caixa de Papelão Detergente",
    "CAIXA RECICLADA": "Caixa de Papelão Reciclada",
    "CAIXA TOMATE PELADO": "Caixa de Papelão Tomate Pelado",
    "CANETA": "Caneta Esferográfica",
    "CANETA BIC CRISTAL": "Caneta Esferográfica BIC Cristal",
    "CANETA QUADRO BRANCO AZUL": "Caneta Marcador para Quadro Branco Azul",
    "CANETA QUADRO BRANCO PRETA": "Caneta Marcador para Quadro Branco Preta",
    "CANETA VERMELHA": "Caneta Esferográfica Vermelha",
    "CAPA BANCO EMPILHADEIRA": "Capa para Banco de Empilhadeira",
    "CAPA DE CHUVA": "Capa de Chuva",
    "CARRINHO P/ CPU": "Carrinho / Suporte com Rodízios para CPU",
    "CHAVEIROS COM ETIQUETAS": "Chaveiro com Etiqueta",
    "CLIPS 3/0": "Clipes para Papel Nº 3/0",
    "CLIPS 4/0": "Clipes para Papel Nº 4/0",
    "CLIPS 8/0": "Clipes para Papel Nº 8/0",
    "COLA QUENTE": "Bastão de Cola Quente",
    "COLETE": "Colete de Segurança",
    "COPO 200ML CX C/2500 UND": "Copo Descartável 200 ml (Caixa c/ 2.500 Unidades)",
    "COPO 50ML CAFEZINHO": "Copo Descartável 50 ml (Cafezinho)",
    "DISPLAY PORTA FOLHA A4": "Display Porta-Folha A4",
    "DUREX": "Fita Adesiva Durex",
    "DUREX PEQUENO": "Fita Adesiva Durex Pequena",
    "ELÁSTICO": "Elástico",
    "ENVELOPE MARROM G": "Envelope Pardo (Marrom) Grande",
    "ENVELOPE PLASTICO C/100 UND C/FURO": "Envelope Plástico com Furo (Pacote c/ 100 Unidades)",
    "ESCANINHO": "Escaninho Organizador",
    "ESCANINHO USADO": "Escaninho Organizador (Usado)",
    "ESPANADOR CABO LONGO/EXTENSOR": "Espanador com Cabo Longo / Extensor",
    "ESTILETE": "Estilete Comum",
    "ETIQUETA 34X23X3c CODIGO DE BARRAS": "Etiqueta Código de Barras 34x23 mm (3 Colunas)",
    "ETIQUETA AMARELA": "Etiqueta Adesiva Amarela",
    "ETIQUETA AZUL": "Etiqueta Adesiva Azul",
    "ETIQUETA BOPP 102X230": "Etiqueta BOPP 102x230 mm",
    "ETIQUETA BOPP 102X38": "Etiqueta BOPP 102x38 mm",
    "ETIQUETA BOPP 30M 100X50": "Etiqueta BOPP 100x50 mm (Rolo 30m)",
    "ETIQUETA BRANCA": "Etiqueta Adesiva Branca",
    "ETIQUETA CINZA": "Etiqueta Adesiva Cinza",
    "ETIQUETA COUCHE 102X63": "Etiqueta Couchê 102x63 mm",
    "ETIQUETA COUCHÊ 30M 102X38": "Etiqueta Couchê 102x38 mm (Rolo 30m)",
    "ETIQUETA LARANJA": "Etiqueta Adesiva Laranja",
    "ETIQUETA ROSA": "Etiqueta Adesiva Rosa",
    "ETIQUETA VERDE": "Etiqueta Adesiva Verde",
    "ETIQUETA VERMELHA": "Etiqueta Adesiva Vermelha",
    "ETIQUETA VERMELHA 30M": "Etiqueta Adesiva Vermelha (Rolo 30m)",
    "EXTRATOR": "Extrator de Grampos",
    "FILIPAPER": "Papel Especial Filipaper",
    "FILME": "Filme Stretch",
    "FILME TRANSPORTADORAS": "Filme Stretch para Transportadoras",
    "FITA GOMADA": "Fita Gomada (Com Logo)",
    "FITA GOMADA SEM LOGO": "Fita Gomada (Sem Logo)",
    "FOLHA PAPEL": "Folha de Papel",
    "GRAFITE 0.7": "Grafite 0.7 mm",
    "GRAMPEADOR COMUM PQ": "Grampeador Comum Pequeno",
    "GRAMPO 23/10 C/5000": "Grampo para Grampeador 23/10 (Caixa c/ 5.000)",
    "GRAMPO 26/8": "Grampo para Grampeador 26/8",
    "GRAMPO TRILHO C/50": "Grampo Trilho Plástico/Metal (Pacote c/ 50)",
    "INTERFOLHA": "Papel Toalha Interfolha",
    "JALECO BRIM MANGA LONGA M": "Jaleco de Brim Manga Longa — Tam. M",
    "JALECO BRIM MANGA LONGA P": "Jaleco de Brim Manga Longa — Tam. P",
    "LANTERNA DE EMERGENCIA": "Lanterna de Emergência",
    "LIVRO OCORRENCIA PORTARIA 200 FLS": "Livro de Ocorrência Portaria (200 Folhas)",
    "LIVRO OCORRENCIA PORTARIA 50 FLS": "Livro de Ocorrência Portaria (50 Folhas)",
    "LUVA ACRILICO LATEX": "Luva de Acrílico/Látex",
    "LUVA AMARELA": "Luva de Látex Amarela",
    "LUVA DANNY NEOPRENE (TAM.G)": "Luva Danny Neoprene — Tam. G",
    "LUVA DANNY TATIL BLACK (TAM.G)": "Luva Danny Tátil Black — Tam. G",
    "LUVA SOLDADOR FORRADA": "Luva de Soldador Forrada",
    "LUVA VDBNIT MALHA (TAM. G)": "Luva VDBNIT Malha — Tam. G",
    "LUVAS PRETA": "Luva Preta",
    "LÁPIS": "Lápis Preto",
    "MEIAO TERMICO TAM U": "Meião Térmico — Tamanho Único",
    "MEXEDOR DE CAFÉ": "Mexedor de Café",
    "MOLHA DEDO": "Molha-Dedos",
    "MOUSE PAD": "Mousepad",
    "MOUSE PAD/PUNHO": "Mousepad com Apoio de Punho",
    "MÁSCARAS": "Máscara de Proteção",
    "PANO MICROFIBRA": "Pano de Microfibra",
    "PAPEL HIG.ROLÃO": "Papel Higiênico Rolão",
    "PASTA ABA 5,5": "Pasta Aba 5,5 cm",
    "PASTA ABA ELÁSTICO": "Pasta Aba com Elástico",
    "PILOTO AZUL": "Pincel Atômico (Piloto) Azul",
    "PILOTO PRETA": "Pincel Atômico (Piloto) Preto",
    "PILOTO VERDE": "Pincel Atômico (Piloto) Verde",
    "PILOTO VERMELHA": "Pincel Atômico (Piloto) Vermelho",
    "PORTA CANETA": "Porta-Canetas",
    "POST IT": "Bloco Adesivo Post-it",
    "Post-it Marcador Papel Peq Bl 3m": "Marcador de Página Post-it Papel Pequeno (3M)",
    "Post-it Marcador Papel Peq Invertido": "Marcador de Página Post-it Papel Pequeno Invertido",
    "REAB DE QUAD BRANCO AZUL": "Reabastecedor para Quadro Branco Azul",
    "REAB DE QUAD BRANCO PRETO": "Reabastecedor para Quadro Branco Preto",
    "REAB DE QUAD BRANCO VERMELHO": "Reabastecedor para Quadro Branco Vermelho",
    "REABASTECEDOR AZUL": "Reabastecedor de Pincel Azul",
    "REABASTECEDOR PRETO": "Reabastecedor de Pincel Preto",
    "REABASTECEDOR VERMELHA": "Reabastecedor de Pincel Vermelho",
    "RECIBO COMERCIAL": "Talão de Recibo Comercial",
    "REFIS DE PERFECT MOP": "Refil de Perfect Mop",
    "RIBBON ZEBRA PEQUENA": "Ribbon para Impressora Zebra Pequena",
    "RODO REFORÇADO 1M": "Rodo Reforçado 1 Metro",
    "SACO LISO 300x400x0,6MC ARROZ": "Saco Plástico Liso 300x400 mm x 0,06 micras (Arroz)",
    "SACO LISO 40X60X10MC (SABAO EM PO)": "Saco Plástico Liso 40x60 cm x 0,10 micras (Sabão em Pó)",
    "SACO LISO 500x700x10MC FARDO": "Saco Plástico Liso 500x700 mm x 0,10 micras (Fardo)",
    "SACO LISO 500x700x15MC FARDO": "Saco Plástico Liso 500x700 mm x 0,15 micras (Fardo)",
    "SACO LISO 500x800x0,06 MC": "Saco Plástico Liso 500x800 mm x 0,06 micras",
    "SACO LISO 500x800x15MC CESTA": "Saco Plástico Liso 500x800 mm x 0,15 micras (Cesta)",
    "SACO LISO 600x900x0,10MC": "Saco Plástico Liso 600x900 mm x 0,10 micras",
    "SACO LISO 600x900x0,6MC CESTA": "Saco Plástico Liso 600x900 mm x 0,06 micras (Cesta)",
    "SACO LISO 700x700x0,6MC CANELA": "Saco Plástico Liso 700x700 mm x 0,06 micras (Canela)",
    "SACO LISO 900x1000x0,60MC LIXO": "Saco Plástico Liso 900x1000 mm x 0,60 micras (Lixo)",
    "TECLADO USADO": "Teclado (Usado)",
    "TECLADO NOVO": "Teclado (Novo)",
    "TENIS 35 VULCAFLEX": "Tênis de Segurança Vulcaflex — Tam. 35",
    "TESOURA": "Tesoura Comum",
    "TESOURA 7.1/2 (CINZA)": 'Tesoura 7.1/2" (Cinza)',
    "VASSOURA": "Vassoura Comum",
    "VASSOURA 1,20": "Vassoura 1,20 m",
    "VASSOURA DE BRUXA": "Vassoura de Bruxa (Piaçava/Jardim)",
    "VASSOURA PELO ANIMAL": "Vassoura de Pelo Animal",
    "DISPLAY PORTA FOLHA A4": "Display Porta-Folha A4",
}
for _t in range(34, 48):
    MAPA[f"BOTA {_t} MARLUVAS"] = f"Bota de Segurança Marluvas — Tam. {_t}"
for _t in ("G", "GG", "M", "P"):
    MAPA[f"PROTETOR DE LOMBAR TAM.{_t}"] = f"Protetor de Lombar (Cinta Ergonômica) — Tam. {_t}"


def norm(s):
    s = unicodedata.normalize("NFD", str(s or ""))
    return " ".join("".join(x for x in s if not unicodedata.combining(x)).casefold().split())


def init(c):
    c.execute("CREATE TABLE IF NOT EXISTS wms_apelidos(nome TEXT PRIMARY KEY, item_id INTEGER)")


def semear(c):
    """Agente: cria os itens novos e liga os nomes da planilha aos itens oficiais. Pode rodar quantas vezes quiser."""
    import wms
    rel = {"criados": [], "ligados": 0, "faltando": []}
    por_nome = {norm(r[1]): r[0] for r in c.execute("SELECT id, nome FROM wms_itens")}
    for nome in NOVOS:
        if norm(nome) not in por_nome:
            iid = wms.salvar_item(c, {"nome": nome, "unidade": "un", "minimo": 0}, None)
            por_nome[norm(nome)] = iid; rel["criados"].append(nome)
    for origem, destino in MAPA.items():
        iid = por_nome.get(norm(destino))
        if not iid:
            rel["faltando"].append(f"{origem} -> {destino}"); continue
        c.execute("INSERT OR REPLACE INTO wms_apelidos(nome, item_id) VALUES(?, ?)", (norm(origem), iid))
        rel["ligados"] += 1
    c.commit()
    return rel


def buscar(c, nome):
    """Usado pelo sincronizador: devolve a lista (0 ou 1 item) ligada ao nome da planilha."""
    import wms
    r = c.execute("SELECT item_id FROM wms_apelidos WHERE nome=?", (norm(nome),)).fetchone()
    return wms.itens(c, r[0]) if r else []
'''

MUDANCAS = {
    "wms.py": [
        ("import seguranca, planilha\n", "import seguranca, planilha, apelidos\n"),
        ("    planilha.init(c)\n", "    planilha.init(c)\n    apelidos.init(c)\n    apelidos.semear(c)\n"),
    ],
    "planilha.py": [
        ("    import wms\n", "    import wms, apelidos\n"),
        ("        l = itens.get(norm(nome), [])\n", "        l = itens.get(norm(nome), []) or apelidos.buscar(c, nome)\n"),
    ],
    "nexlog.py": [
        ('"wms_notas", "wms_config", "wms_sync")', '"wms_notas", "wms_config", "wms_sync", "wms_apelidos")'),
    ],
}


def pausar():
    try:
        input("\nPressione Enter para fechar...")
    except EOFError:
        pass


def main():
    os.chdir(os.path.dirname(os.path.abspath(__file__)))  # trabalha na pasta do próprio instalador
    for f in ("wms.py", "planilha.py", "nexlog.py"):
        if not os.path.exists(f):
            sys.exit(f"Arquivo {f} não encontrado. Rode este instalador DENTRO da pasta do NexLog.")
    if os.path.exists("apelidos.py") or "apelidos.init" in open("wms.py", encoding="utf-8").read():
        sys.exit("Já parece instalado (apelidos.py ou apelidos.init encontrado). Nada foi alterado.")
    compile(APELIDOS, "apelidos.py", "exec")
    print("[ok] apelidos.py validado")
    novos = {}
    for arq, lista in MUDANCAS.items():
        s = open(arq, encoding="utf-8", newline="").read()
        crlf = "\r\n" in s
        s = s.replace("\r\n", "\n")
        for velho, novo in lista:
            n = s.count(velho)
            if n != 1:
                sys.exit(f"{arq}: trecho encontrado {n} vez(es), esperado 1: {velho.strip()!r}. Nada foi alterado.")
            s = s.replace(velho, novo)
        compile(s, arq, "exec")
        novos[arq] = s.replace("\n", "\r\n") if crlf else s
        print(f"[ok] {arq} validado")
    for arq, s in novos.items():
        shutil.copy2(arq, arq + ".bak")
        open(arq, "w", encoding="utf-8", newline="").write(s)
        print(f"[ok] {arq} atualizado (cópia em {arq}.bak)")
    open("apelidos.py", "w", encoding="utf-8", newline="").write(APELIDOS)
    print("[ok] apelidos.py criado")
    print("\nInstalado. Reinicie o NexLog com NexLog-reiniciar.bat.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if e.code:
            print("\nERRO:", e.code)
    except Exception:
        traceback.print_exc()
    pausar()
