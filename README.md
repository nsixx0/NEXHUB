# NexLog Hub

Sistema interno da empresa para **controlar compras do Mercado Livre** e **gerenciar o estoque**, num só lugar, com login único e permissões por usuário.

Roda em um único PC (ou servidor) da empresa e é acessado pelo navegador por qualquer computador da rede. **Não precisa instalar nada além do Python**: usa apenas a biblioteca padrão (servidor HTTP e banco SQLite embutidos).

---

## Sumário

- [O que o sistema faz](#o-que-o-sistema-faz)
- [Requisitos](#requisitos)
- [Estrutura dos arquivos](#estrutura-dos-arquivos)
- [Instalação e primeiro acesso](#instalação-e-primeiro-acesso)
- [Rodando em segundo plano (Windows)](#rodando-em-segundo-plano-windows)
- [Módulo Compras](#módulo-compras)
- [Aparência: modo claro e escuro](#aparência-modo-claro-e-escuro)
- [Módulo Estoque](#módulo-estoque)
- [Usuários e permissões](#usuários-e-permissões)
- [Dados, anexos e backup](#dados-anexos-e-backup)
- [Atualizando o sistema sem perder dados](#atualizando-o-sistema-sem-perder-dados)
- [Variáveis de ambiente](#variáveis-de-ambiente)
- [Segurança](#segurança)
- [Como o código está organizado](#como-o-código-está-organizado)
- [Solução de problemas](#solução-de-problemas)

---

## O que o sistema faz

O NexLog Hub é uma tela inicial (o **Hub**) com login único, a partir da qual cada usuário abre os aplicativos aos quais tem acesso:

| Aplicativo | Para que serve |
|---|---|
| **Compras Mercado Livre** | Lançar as compras da empresa, anexar notas fiscais, acompanhar boletos, devoluções e o saldo do Mercado Pago. |
| **Estoque** | Registrar entradas e saídas de itens, controlar validade, acompanhar estoque mínimo e gerar lista de reposição em PDF. |
| **Usuários** (somente administrador) | Criar usuários, definir senha e escolher quem acessa cada aplicativo. |

O visual segue um tema único (verde `#68c235` e cinza `#545455`) e a logo pode ser trocada colocando um `logo.png` na pasta.

## Requisitos

- **Python 3.9 ou superior** (no Windows, marque *Add Python to PATH* na instalação).
- Nenhuma biblioteca extra (`pip install` não é necessário).
- Um PC que fique ligado enquanto o sistema estiver em uso.

## Estrutura dos arquivos

Mantenha todos juntos na mesma pasta:

```
nexlog/
├── nexlog.py                        servidor + login + usuários/permissões  ← é este que você executa
├── compras.py                       módulo Compras
├── wms.py                           módulo Estoque
├── tema.py                          visual compartilhado (CSS) e logo embutida
├── seguranca.py                     validações e proteções compartilhadas (senha, uploads, CSRF)
├── certificado/                     (opcional) cert.pem + key.pem -> ativa HTTPS automaticamente
├── logo.png                         (opcional) substitui a logo embutida
├── NexLog-iniciar.vbs               inicia o sistema oculto, sem janela
├── NexLog-iniciar-com-windows.bat   faz o sistema abrir sozinho ao ligar o Windows
├── NexLog-parar.bat                 encerra o sistema
└── README.md
```

Criados automaticamente na primeira execução:

```
nexlog.db        banco de dados SQLite (todos os dados)
anexos/          notas fiscais enviadas (compras/ e estoque/)
backup/          cópias de segurança automáticas
nexlog.db        (inclui a tabela de auditoria: quem entrou, quando e de onde)
nexlog.log       mensagens e erros (quando iniciado em segundo plano)
nexlog.pid       identificador do processo em execução
```

## Instalação e primeiro acesso

1. Copie a pasta do projeto para o PC que vai hospedar o sistema.
2. Execute:
   ```
   python nexlog.py
   ```
   (ou dê duplo clique em `NexLog-iniciar.vbs` para rodar em segundo plano).
3. O endereço de acesso aparece na tela (ex.: `http://NOME-DO-PC`). O sistema tenta a porta **80** e, se estiver ocupada, a **8080**.
4. No primeiro acesso, entre com o usuário **`admin`** e a **senha temporária** mostrada na tela (ou em `nexlog.log`, se iniciou em segundo plano). O sistema pede para você criar uma senha nova.
5. Em **Usuários**, cadastre as pessoas e defina quem acessa Compras e/ou Estoque.

### Migrando do app de Compras antigo (`app.py`)

Se você já usava o app de Compras anterior:

1. Copie para a pasta do projeto o `compras.db` e a pasta `notas` do app antigo.
2. Na primeira execução, tudo é importado automaticamente: compras, notas fiscais, setores, formas de pagamento e usuários (com as mesmas senhas).
3. O usuário que era `admin` no Compras vira **Administrador geral** do Hub.
4. Os arquivos antigos **não são alterados**.

> Antes de usar o Hub no lugar do `app.py`, encerre o `app.py` (os dois usam a porta 80/8080). Para testar em paralelo, use outra porta: `set NEXLOG_PORTA=8090`.

## Rodando em segundo plano (Windows)

O sistema pode rodar sem janela e sem ícone na barra de tarefas:

| Arquivo | O que faz |
|---|---|
| `NexLog-iniciar.vbs` | Inicia oculto (usa `pythonw`). Mensagens e erros vão para `nexlog.log`. |
| `NexLog-iniciar-com-windows.bat` | Execute **uma vez** para criar um atalho na pasta Inicializar: o sistema passa a abrir sozinho quando o Windows liga. |
| `NexLog-parar.bat` | Encerra o sistema (como ele não tem janela, não dá para simplesmente fechar). |

O sistema impede abrir duas cópias ao mesmo tempo, para que não briguem pela porta nem pelo banco.

## Módulo Compras

Controle dos lançamentos de compras feitas no Mercado Livre.

**Navegação (vale para Compras e Estoque)**
- O ícone de **três linhas** no canto esquerdo do cabeçalho abre o **menu lateral** (Hub, telas do aplicativo, exportação e, para administradores, o histórico de edições).
- Os **filtros** ficam sempre no botão **Filtros**, no canto superior direito do cartão, com um contador de filtros ativos.

**Tela principal**
- Painel com **Total lançado** (já descontadas as devoluções), **Boletos em análise** e **Saldo Mercado Pago**. Total e boletos **acompanham a busca e os filtros** de quem está consultando (só na tela dessa pessoa).
- Tabela ajustada à largura da tela (**sem rolagem lateral**), abrindo no início, com os lançamentos mais recentes no topo. Clique no título de uma coluna para **ordenar**.
- Busca por produto/observação/NF e, em **Filtros**: **período** (De/Até, com atalhos *Este mês* e *Mês passado*), **setor** e **forma de pagamento**.
- **Duplicar** uma compra abre o formulário já preenchido, com a data de hoje, para você revisar antes de salvar.
- **Exportar CSV** (separador `;`, abre direto no Excel), no menu lateral.

**Nova compra / Editar**
- O formulário abre em um **popup** sobre a página. Fecha com *Cancelar*, com `Esc` ou automaticamente ao salvar.
- Campos: data, produto, quantidade, valor, forma de pagamento, setor responsável, nº da nota fiscal e observação.
- Anexo de notas fiscais (PDF, XML, PNG, JPG, até 20 MB cada), vários por compra.

**Formas de pagamento** têm um *tipo*, que muda o comportamento:

| Tipo | Comportamento |
|---|---|
| Comum | Pix, cartão etc. Apenas registra a compra. |
| Boleto | Habilita a **situação** (*Em análise* / *Concluído*) e o campo de **devolução**. |
| Saldo Mercado Pago | A compra é descontada do saldo do Mercado Pago. |

**Devoluções**
- No boleto, o botão **Devolver tudo** lança a devolução do valor total (e **Desfazer devolução** reverte).
- O valor devolvido só entra no saldo do Mercado Pago quando o boleto é marcado como **Concluído**; antes disso aparece como *Aguardando boleto*.

**Cadastros** (somente administrador): inclusão e exclusão de setores e formas de pagamento. Um cadastro em uso por compras já lançadas não pode ser excluído.

**Quem pode o quê**: qualquer usuário com acesso lança e edita compras; **só o administrador exclui** compras e remove arquivos anexos.

## Aparência: modo claro e escuro

O botão no topo (lua/sol) alterna entre **modo claro e escuro** em Hub, Compras e Estoque. A escolha fica salva no navegador de cada pessoa e vale para os três aplicativos. O **menu lateral** (botão ☰) tem ícones, seção ativa destacada e botão de fechar redondo.

## Módulo Estoque

Controle de movimentações de itens (WMS simples).

- **Itens** com código (gerado automaticamente se não informado), nome, unidade, estoque mínimo, localização e **categoria**.
- **Categoria Consumível**: o cadastro pede o **prazo de validade em dias**. Nas entradas desse item, a data de validade é calculada sozinha (data da entrada + dias), podendo ser alterada. Itens de outras categorias não têm validade.
- **Entradas**: quantidade, valor unitário, validade, fornecedor, nota fiscal e anexos. A primeira entrada de um item novo já cria o item.
- **Saídas**: quantidade, setor, motivo, número da **requisição** e anexo da **requisição dos itens** (PDF, XML, PNG ou JPG) no lugar da nota fiscal. O sistema considera que a saída consome primeiro o lote que **vence antes** (FEFO).
- **Saldo** calculado a partir das movimentações, com alerta de item **abaixo do mínimo**.
- **Controle de validade** por lote com saldo restante.
- **Painel (dashboard)** por período (em **Filtros**): itens, itens abaixo do mínimo, lotes vencidos/a vencer em 30 dias, saídas por setor, itens mais retirados e entradas/saídas por mês.
- **Histórico** com filtros (item, tipo, setor, período); os totais no topo acompanham o filtro. Com um item filtrado, mostra entradas, saídas (consumo), média por mês no período e saldo atual.
- **Popup de detalhes**: ao clicar em um lançamento (Histórico) ou em um item (Estoque/Painel), abre uma janela com os dados do lançamento, saldo, custo médio, consumo de 30/90 dias, consumo mensal, cobertura estimada, última compra, lotes/validades e últimas movimentações.
- **Inventário** (qualquer usuário): você informa a quantidade contada de cada produto e o sistema lança a **diferença como ajuste** (marcado como *Inventário*, com o nome de quem contou). Ajustes de inventário **não entram no consumo** nem nas sugestões de reposição.
- **Reposição**: lista do que precisa ser comprado para cobrir um número de meses de consumo, com **PDF** para imprimir.
- **Etiquetas de código de barras** (menu *Etiquetas*): escolha os itens e a quantidade de cópias, o **modelo** (Nome + código, Só código de barras, Completa com localização/unidade, Prateleira), o **papel** (rolo de impressora térmica ou folha A4 com várias etiquetas) e o **tamanho** (30×20, 40×25, 50×30, 60×40, 80×50, 100×50, 100×70, 100×150 mm ou personalizado). Há pré-visualização em tamanho real. O código é **Code 128**, gerado no próprio navegador (sem internet), e lê em qualquer leitor comum. Na janela de impressão deixe a escala em 100% e as margens em "Nenhuma" (rolo). Também dá para imprimir a etiqueta de um item direto do popup de detalhes.
- **Exportação CSV** das movimentações e **modelos** de PDF/CSV configuráveis pelo administrador (incluindo logo).
- Uma entrada não pode ser excluída se já houver saídas que dependem dela.

## Usuários e permissões

- Cada usuário tem **login, nome e senha**. As senhas ficam guardadas apenas como hash (PBKDF2-SHA256, 200 mil iterações, com salt individual).
- Senhas novas precisam ter **6 ou mais caracteres**. Como a senha é curta, o bloqueio contra tentativas repetidas (veja Segurança) é o que protege as contas: prefira senhas que não sejam sequências óbvias.
- **Administrador geral** acessa tudo e gerencia usuários.
- Para os demais, o administrador define, por aplicativo, o papel **user** ou **admin** (ou nenhum acesso).
- Usuários novos e senhas redefinidas exigem **troca de senha no primeiro acesso**.
- Usuários podem ser **desativados** sem apagar o histórico.

## Dados, anexos e backup

Tudo fica em um único arquivo SQLite (`nexlog.db`) mais a pasta `anexos/`.

**Backup automático**, na pasta `backup/`:
- Um **espelho do banco** é atualizado **a cada alteração** feita no sistema.
- Uma **cópia diária** datada (`nexlog_AAAA-MM-DD.db`), mantendo os **últimos 30 dias**.
- Cópia dos **anexos**.

**Restauração automática**: a cada inicialização, se o banco sumiu, está corrompido ou tem menos dados que o backup, o sistema restaura a partir do backup (guardando o banco anterior como `nexlog.db.antes-restauracao`).

**Aviso de falha**: se o backup automático falhar (disco cheio, pasta inacessível etc.), o administrador geral vê uma **faixa vermelha** no topo do Hub e dos aplicativos.

**Restaurar por módulo** (Hub → **Backup**): é possível restaurar **só Compras**, **só Estoque** ou **os dois juntos** a partir de uma cópia diária (o estado do sistema no fim daquele dia).
- O **administrador de um aplicativo** restaura apenas o módulo dele; **os dois juntos** só o administrador geral.
- A tela mostra quantos registros há hoje e quantos há na cópia, e avisa que o que foi lançado depois dela será desfeito.
- Exige a **senha do administrador** e a digitação de `RESTAURAR`. Senha errada é registrada e conta para o bloqueio de tentativas.
- Antes de restaurar, o sistema guarda uma **cópia para desfazer** (pasta `backup/desfazer/`, últimas 20); ela aparece na mesma lista e pode ser restaurada.
- Tudo ou nada: se algo falhar no meio, nada é alterado. Usuários, senhas e permissões não mudam. Campos novos que a cópia antiga não tem ficam com o valor padrão.

**Histórico de edições** (Hub → **Histórico**, ou menu lateral de cada aplicativo): quem lançou, editou (com o valor **antes → depois**), excluiu, anexou, restaurou ou fez inventário, com data e hora.
- O **administrador geral** vê tudo (inclusive acessos e IPs).
- O **administrador de um aplicativo** vê só o histórico daquele aplicativo, sem IPs.

> **Recomendado:** aponte o backup para **outro disco ou outro PC** com `NEXLOG_BACKUP` (ex.: `D:\Backup_NexLog`). Backup no mesmo disco não protege contra falha do disco.

## Atualizando o sistema sem perder dados

As alterações de código ficam nos arquivos `.py`; os dados ficam em `nexlog.db` e `anexos/`, que **não mudam** ao trocar os arquivos.

1. Faça uma cópia da pasta atual (por segurança).
2. Substitua apenas os arquivos `.py` alterados (ex.: `compras.py`).
3. O servidor lê o código só quando inicia, então a mudança passa a valer após reiniciar: execute `NexLog-parar.bat` e depois `NexLog-iniciar.vbs`. A indisponibilidade dura poucos segundos.
4. Para testar antes sem derrubar o sistema em uso, rode uma cópia da pasta em outra porta: `set NEXLOG_PORTA=8090` e depois `python nexlog.py`.

Se algo der errado, volte os arquivos antigos e reinicie.

## Variáveis de ambiente

| Variável | Para que serve | Padrão |
|---|---|---|
| `NEXLOG_PORTA` | Força uma porta específica (útil para testes em paralelo). | `80`/`8080` (HTTP) ou `443`/`8443` (HTTPS) |
| `NEXLOG_HOST` | Endereço em que o sistema escuta (`127.0.0.1` = só este PC; IP da VPN = só pela VPN). | `0.0.0.0` (toda a rede) |
| `NEXLOG_CERT` / `NEXLOG_KEY` | Caminho do certificado e da chave para ativar HTTPS. | `certificado/cert.pem` e `key.pem` |
| `NEXLOG_BACKUP` | Pasta de backup (de preferência em outro disco/PC). | `backup/` ao lado do `nexlog.py` |

## Segurança

### O que o sistema já faz

| Proteção | Como funciona |
|---|---|
| **Senhas** | Só o hash é guardado (PBKDF2-SHA256, 200 mil iterações, salt individual), comparado em tempo constante. Mínimo de 6 caracteres. |
| **Sessões** | Token aleatório de 256 bits; o banco guarda só o **hash** do token (quem copiar o `nexlog.db` não consegue usar sessões ativas). Expira em 12 h, é encerrada no logout e ao trocar/redefinir senha ou desativar o usuário. |
| **Cookie** | `HttpOnly` (JavaScript não lê), `SameSite=Strict` e `Secure` quando está em HTTPS. |
| **Força bruta** | Bloqueio de 5 minutos após 5 erros por login e após 20 erros por IP. Usuário inexistente gasta o mesmo tempo que um existente (não revela quais logins existem). |
| **CSRF** | Além do `SameSite=Strict`, toda requisição que altera dados precisa vir do próprio site (confere `Origin`/`Sec-Fetch-Site`). |
| **XSS** | Todo campo é validado no servidor (data, forma de pagamento, setor e situação só aceitam valores válidos) e escapado na tela. Cabeçalho CSP restringe de onde a página pode carregar/enviar dados. |
| **Cabeçalhos** | `Content-Security-Policy`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control: no-store`, `Permissions-Policy` e, em HTTPS, `Strict-Transport-Security`. A versão do Python/servidor não é divulgada. |
| **Uploads** | Limite de 20 MB; o conteúdo precisa bater com a extensão (um `.html` renomeado para `.pdf` é recusado); XML com `<!ENTITY` é recusado; **XML é sempre baixado** (não abre no navegador). |
| **Entradas** | Corpo JSON limitado a 1 MB; números `NaN`/infinito/negativos recusados; tamanhos de texto limitados; consultas SQL sempre parametrizadas. |
| **Erros** | A tela mostra mensagem genérica; o detalhe técnico fica só no `nexlog.log`. |
| **Servidor** | Conexões lentas/paradas são derrubadas em 30 s; só uma instância por vez. |
| **Auditoria** | Tabela `auditoria` no banco: logins (ok, falha, bloqueio), logout, trocas de senha, alterações de usuários, restaurações de backup e todas as alterações de Compras e Estoque (com antes → depois). Veja em *Histórico de edições*. |

### Ative o HTTPS (criptografia do tráfego) — importante

Sem HTTPS, **senha e dados trafegam sem criptografia** na rede. Ao iniciar, o NexLog avisa qual modo está usando. Para ativar, coloque o certificado na pasta `certificado/` (arquivos `cert.pem` e `key.pem`) ou aponte `NEXLOG_CERT` e `NEXLOG_KEY`, e reinicie. O HTTPS passa a usar as portas **443** (ou 8443).

Como conseguir o certificado:

1. **Certificado próprio** (rede interna; o navegador avisa uma vez, é só confiar): com o OpenSSL instalado,
   ```
   openssl req -x509 -newkey rsa:2048 -nodes -keyout key.pem -out cert.pem -days 825 -subj "/CN=NOME-DO-PC"
   ```

### Acesso de casa: faça assim

- **Não abra a porta do NexLog no roteador para a internet.** Se precisar acessar de casa, use a VPN da empresa (ou a do roteador, como WireGuard/OpenVPN) ou uma área de trabalho remota (ex.: o próprio Área de Trabalho Remota do Windows) para controlar o PC da empresa.
- Para o sistema só aceitar conexões da VPN/deste PC, defina `NEXLOG_HOST` com o IP da VPN (ou `127.0.0.1`).

### O que o sistema NÃO faz (cuidados seus)

- **Criptografia dos arquivos no disco**: o `nexlog.db`, os anexos e os backups ficam legíveis para quem tiver acesso ao PC. Ative o **BitLocker** (Windows) no disco do sistema e no disco de backup, e deixe a pasta do NexLog acessível apenas para as contas que precisam.
- **Backup em outro local**: aponte `NEXLOG_BACKUP` para outro disco/PC (de preferência criptografado).
- **Contas**: use senhas diferentes das de outros serviços e desative quem sair da empresa.
- **Windows e Python atualizados**, e antivírus ativo no PC.
- **Não suba para o GitHub** o banco, os anexos, o backup, os logs nem a pasta `certificado/` (use o `.gitignore`).
- Cada usuário só troca a própria senha no primeiro acesso; depois, quem redefine é o administrador.

## Como o código está organizado

- **`nexlog.py`** — servidor HTTP (`ThreadingHTTPServer`), login e sessões, gestão de usuários/permissões, backup/restauração e a página do Hub. Roteia `/compras/...` e `/estoque/...` para os módulos.
- **`compras.py`** e **`wms.py`** — cada módulo expõe `init(c)` (cria suas tabelas) e `handle(...)` (atende suas rotas de API) e traz a própria página HTML/JS embutida. Compras usa o prefixo de tabelas `cmp_*` e Estoque usa `wms_*`.
- **`tema.py`** — CSS e logo compartilhados.
- **Avisos no Hub**: cada módulo pode expor `avisos(c)`; o Hub mostra só o que exige ação (ex.: itens abaixo do mínimo, lotes vencendo) e só para quem tem acesso ao aplicativo. Compras não gera avisos.
- **`seguranca.py`** — validação de senha, de números/datas e de uploads, cabeçalhos de download e verificação de origem (CSRF).

**Para adicionar um novo aplicativo ao Hub**: crie um módulo com `init()` e `handle()` e registre-o no dicionário `APPS` em `nexlog.py`. Ele passa a aparecer no Hub e na tela de permissões.

## Solução de problemas

| Problema | O que fazer |
|---|---|
| "Python não encontrado" ao iniciar | Instale o Python 3.9+ marcando *Add Python to PATH*. |
| "Não foi possível abrir as portas" | O sistema (ou outro programa, como o `app.py` antigo) já está usando as portas 80/8080. Encerre-o ou use `NEXLOG_PORTA`. |
| Não sei a senha do `admin` | Se for o primeiro acesso, veja `nexlog.log`. Depois, outro administrador pode redefinir a senha em **Usuários**. |
| Não abre em outro computador | Use o endereço mostrado na inicialização e libere a porta (80/8080) no firewall do Windows. |
| O navegador avisa que o certificado não é confiável | É um certificado próprio (autoassinado). Confie no certificado no navegador (basta fazer uma vez por computador) ou use um certificado emitido por uma autoridade (ex.: o da sua empresa). |
| Todos foram deslogados após atualizar | Esperado na primeira vez: as sessões antigas (sem hash) deixam de valer. |
| Quero ver erros | Abra `nexlog.log` (quando iniciado em segundo plano) ou rode `python nexlog.py` em um terminal. |
| Sistema não encerra | Execute `NexLog-parar.bat` (usa o número do processo em `nexlog.pid`). |
