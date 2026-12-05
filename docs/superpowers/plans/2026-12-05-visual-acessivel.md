# Visual acessível Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Execute a tarefa de UI como uma unidade coesa; root verifica no navegador e publica depois da revisão.

**Goal:** Tornar o sistema mais bonito e legível para pessoas mais velhas, com revisão guiada aprovada.

**Architecture:** Evoluir os templates Jinja e CSS existentes. Um stylesheet compartilhado organiza a apresentação; a fila CRM consulta um registro por vez. Feedback após gravação usa sessão existente, sem alterar o esquema.

**Tech Stack:** FastAPI, Jinja2, CSS local, JavaScript existente, SQLAlchemy, PostgreSQL, Docker.

## Global Constraints

- Especificação: `docs/superpowers/specs/2026-12-05-visual-acessivel-design.md`, aprovada em 05/12/2026.
- Corpo 18 px; dados/menu/textos auxiliares de tarefa >=16 px; botões e campos >=48 px; desktop/celular390px/zoom200%; foco visível e labels.
- Sem alterar schema, dados originais, autenticação, integrações, env privado ou jobs. Sem fonte/CDN externa.
- Testes usam TMPDIR próprio e SQLite temporário de conftest. Banco real fica fora dos testes.

### Task 1: Interface compartilhada e revisão guiada

**Files:**
- Create: `app/static/comfort.css`.
- Modify: `app/templates_web/base.html`, `app/templates_web/login.html`, `app/templates_web/components/base_scripts.html`, `app/templates_web/crm/dashboard.html`, `app/templates_web/crm/review.html`, `app/templates_web/crm/_macros.html`, `app/static/crm.css`, `app/crm/routes.py`.
- Test: `tests/test_crm_web.py`, `tests/test_template_characterization.py`; novo teste de comportamento se necessário.

**Interfaces:** templates recebem as mesmas variáveis existentes; `review(request,page,db)` fornece uma empresa pendente por vez; `classify(company_id,request,db)` mantém validação, auditoria e 409 de formulário antigo. Consulta de empresas mantém PAGE_SIZE50.

- [x] Escrever teste determinístico que cria duas empresas com POST /web/crm/companies/new, exige apenas a primeira na fila, POST classify sem status falha, POST válido salva só a primeira e redireciona; a próxima fila contém a segunda ainda A revisar e feedback real exibido uma vez. Verificar stale409 e fila vazia. Executar antes da implementação e confirmar falha pelo recurso ausente.
- [x] Implementar REVIEW_PAGE_SIZE=1 apenas em review. Após commit confirmado da classificação em revisão, guardar mensagem em sessão quando disponível, consumida na renderização seguinte. Falhas não geram confirmação. Sem SessionMiddleware (testes authfalse), fluxo continua válido.
- [x] Adicionar stylesheet local após base_styles, marca no body se necessária; tokens de cores/tipo/spacing/controles consistentes. Aplicar hierarquia e estados de foco/hover/disabled. Ajustar menu para nomes visíveis e botão Menu; simplificar o recolhimento desktop conforme especificação e preservar drawer móvel/foco/Esc.
- [x] Reorganizar dashboard e review com classes próprias, ação principal, contagens reais, dados de origem e classificação explícita. Formulários e tabelas ganham legibilidade pelo CSS compartilhado. Estilo do login acompanha o tema.
- [x] Rodar testes CRM/auth/webcontracts. Atualizar hashes HTML de caracterização somente após conferir que mudança reflete o novo visual aprovado. Rodar `git diff --check` e revisar diff. Commit apenas arquivos da tarefa, sem docs do root nem banco.

### Verificação e entrega pelo root

- [x] Revisão independente de especificação e qualidade sobre o diff completo.
- [x] Servidor isolado com dados sintéticos e jobsfalse. Playwright valida fluxo real de duas empresas, confirmação, teclado, mobile390, zoom200, contraste dos pares de cores e telas comerciais principais. Screenshots ficam fora do Git.
- [x] Suíte completa uma vez após estabilização. Corrigir falhas reais e rodar cobertura adequada às correções.
- [x] Backup da imagem/config e inventário canônico de todas as tabelas antes do rollout. Build sobre imagem local integrada existente, copiando apenas fonte; schema e dependências não mudam.
- [x] Fast-forward na fonte Docker real, recriar somente app no projeto propostacomercial. Validar saúde, login, rotas protegidas, arquivos privados e inventário idêntico. Commit da entrega, mantendo .DS_Store preexistente.

## Resultado em 05/12/2026

Implementação 77a08af e correções revisadas 25d3c6b, com conformidade e qualidade aprovadas. A suíte final passou com 985 testes e 12 skips. Chromium validou 14 telas de computador e 25 medições incluindo celular390px, zoom real200%, teclado, formulário inválido, gravação explícita, próximo registro pendente, feedback único, conflito409 legível e fila concluída. Nenhum erro de página ou chamada externa foi observado. Texto principal18px, dados/menu16px, controles48px; pares principais de contraste entre7,49:1 e14,13:1. A ficha de cliente foi corrigida para contraste8,13:1/11,63:1(hover), e instrução do importador16px.

Docker propostacomercial atualizado e saudável em localhost8013, com autenticação e jobs pausados preservados. As40tabelas mantiveram contagens e hashes de todas as linhas antes/depois do startup. Imagem anterior, dump PostgreSQL, arquivos CRM e evidências em /Users/mateuscardoso/dev/pai/local-data/adbalancas-8013/backups/visual-acessivel-20261205-094611. O arquivo .DS_Store preexistente foi preservado.
