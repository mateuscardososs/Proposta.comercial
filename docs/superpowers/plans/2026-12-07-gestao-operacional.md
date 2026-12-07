# Gestão operacional Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development. Executar tarefas sequenciais, com revisão de conformidade e qualidade. Root cuida ambiente, testes integrais e deploy.

**Goal:** Executar a análise aprovada para tornar a aplicação utilizável na rotina de Adilson.
**Architecture:** Templates existentes reorganizados; serviços existentes sustentam formulários e ferramentas de IA. Adaptadores pequenos acrescentam financeiro ao protocolo de ações; painel global reutiliza voz/chat e contexto tipado.
**Tech Stack:** FastAPI, Jinja2, CSS/JS locais, SQLAlchemy, PostgreSQL, Docker.

## Global Constraints

- Checkpoint43ee9c0 commitado/enviado antes de alterações. Spec aprovada: docs/superpowers/specs/2026-12-07-gestao-operacional-design.md.
- Nenhuma exclusão de banco/originais, fusão automática, troca de provedor, ativação de jobs, envio de mensagem, chamada externa com dados reais ou movimentação bancária.
- Layout legível existente: corpo18px, informação essencial>=16px, controles>=48px, teclado,390px,zoom200%.
- Preservar .DS_Store e .superpowers/sdd/progress.md preexistentes. Só commitar arquivos próprios. Python em /Users/mateuscardoso/dev/pai/Proposta.comercial/.venv/bin/python; cada processo pytest usa TMPDIR exclusivo existente.
- Testes de comportamento antes da implementação; testes temporários e provedores falsos. Não espelhar CSS em unit tests. Revisão por tarefa; final independente. Não exigir nova aprovação já concedida.

### Task 1: Home curta e serviço antes da proposta

**Files:** app/routers/pages.py, app/routers/services.py, app/templates_web/index.html, app/templates_web/services.html, novos templates de formulário/agenda, app/static/comfort.css ou CSS específico; tests/test_today_routes.py e tests/test_service* pertinentes. Não editar assistant, mensagens, promoções, base.html ou ledger.
**Interfaces:** usar service_record_service e ServiceEventCreate existentes, sem novo esquema; listagem de serviços oferece /web/services/new registrado ANTES da rota dinâmica. Horários completos em /web/agenda (ou rota livre equivalente) preservam dados existentes. Backend calcula contagens antes de cortar listas.
- [ ] Escrever teste com muitas tarefas e serviços: home limita3 em cada área, preserva links e contagens; agenda completa acessível separadamente. Rodar e confirmar RED.
- [ ] Testar GET novo serviço, criação sem proposta, validação de cliente, evento inicial/auditoria e repetição do formulário sem duplicação. Preservar origem/autenticação/mesma origem. Rodar RED.
- [ ] Implementar cartões/resumos curtos sem duplicar plano completo. Botões Novo serviço e Novo lembrete/tarefa; preservar Kanban existente. Nova página agenda contém sugestões completas.
- [ ] Implementar formulário claro com token por sessão existente e confirmação de dados explícita; chamar serviço de domínio, sem bypass de histórico. Contextos sem SessionMiddleware em testes devem continuar seguros ou usar app autenticado de teste.
- [ ] Rodar testes Today, serviço, contratos de páginas; ajustar exigência antiga de plano completo na home para a nova regra. git diff --check, self-review, commit próprio e relatório /tmp/ad-gestao-task1-report.md.

### Task 2: Ferramentas operacionais financeiras e comerciais

**Files:** app/assistant/contracts.py, capabilities.py, service.py, intent_routing.py, response_policy.py, tool_protocol.py; novos adaptadores finance.py/proposals.py; testes de contratos, tools e assistantfinance. Sem templates/JS e sem mudanças de banco/configuração. Modificar rotas assistant apenas se preciso para passar ator/validar contexto; documentar contrato para Task3.
**Interfaces:** comandos tipados consultar_financeiro, preparar_lancamento, corrigir_lancamento, registrar_recebimento_pagamento (baixa administrativa confirmada), preparar_proposta_servico. Usar LancamentoCreate/Update/Move e lancamento_service. Usar AssistantAction existente com token, expiração, requestid e auditoria. Reutilizar mecanismo de confirmação/cancelamento. Contrato opcional AssistantPageContext com client_id,service_call_id,lancamento_id,proposal_id positivos; validar existência/consistência, sem conceder autorização.
- [ ] Escrever RED para consulta sem gravação; draft pagar/receber sem dados suficientes pede esclarecimento; confirmação explícita cria uma vez; correção invalida token; cancelamento não grava; retry não duplica; baixa identifica lançamento e preserva valor/data/auditoria; múltiplos candidatos pedem escolha.
- [ ] Implementar adaptador pelo serviço financeiro existente em transação, reaproveitando resoluções de entidade/data. Não inferir valor ou dar baixa sem confirmação. Não converter pedido financeiro indisponível em tarefa silenciosamente.
- [ ] Registrar ferramentas em ambos os provedores, roteamento e política de evidência sem permitir alegações livres de execução. Contexto se usado é tipado e validado por serviço de aplicação. Fazer preparar orçamento de serviço devolver link seguro ao formulário existente com cliente preenchido e informações de origem, sem inventar documento/criação. Explicitar essa etapa assistida na resposta.
- [ ] Cobrir consultas hoje, agendamento/serviços/lembretes existentes e as novas operações com provedores falsos. Mantêm-se limites de rodadas e confirmações proporcionais; pedidos compostos informam etapas pendentes em vez de afirmar conclusão global falsa.
- [ ] Testes focados antes/depois, revisão própria, commit e /tmp/ad-gestao-task2-report.md com contrato entregue à UI. Não suíte inteira.

### Task 3: Assistente global e comunicação simples

**Files:** base.html, base_scripts.html, assistant.html, assistant_chat.js, assistant_voice*.js, novo componente/painel global e CSS; messages.html, promotions.html,promotion_detail.html e rotas de renderização estritamente necessárias; testes web/JS pertinentes. Task2 contratos/finance não são reescritos; alterações de integração coordenadas.
**Interfaces:** reutilizar /api/assistant/messages e confirmação/voz existentes. Painel único por página, mesma conversa persistida por sessão de navegador; contexto de página conforme Task2. Compatibilidade da rota /web/assistente sem duplicar componentes/listeners. Não expor secrets, não gerar arte/envio em testes.
- [ ] Testar abertura/fechamento por teclado, foco/Esc, navegação mantendo conversa, texto em falha de áudio, contexto não atravessando registro errado, tokens/retry preservados e redirecionamento seguro da página antiga. Usar browser/JS reais, sem dependência nova se desnecessário.
- [ ] Criar botão visível no header e painel acessível desktop/mobile. Reutilizar controladores chat/voz e histórico real, com feedback de ouvindo/transcrevendo/revisando/processando/sucesso/erro. Corrigir afirmações antigas de localidade/autenticação conforme configuração real, sem mudar provider.
- [ ] Simplificar lista de emails com detalhe progressivo e ações legíveis, mantendo todos os campos/rotas e validações de confirmação. Detalhe da extração fica fechado por padrão; configuração de sincronização fica em área secundária, com estado real dos jobs.
- [ ] Transformar campanha em etapas de interface, preservando fluxo backend revisões/destinatários/autorização/tokens. Tudo editável antes da confirmação. Nenhum novo envio/consulta externa. Organizar navegação com foco operacional mantendo acesso às áreas comerciais existentes.
- [ ] Rodar testes relevantes de páginas/JS/auth/voz e corrigir snapshots apenas por mudanças aprovadas. git diff --check, commit próprio, /tmp/ad-gestao-task3-report.md.

### Root: Integração, verificação e rollout

- [ ] Backup PostgreSQL/documentos/CRM privado e imagem anterior, guardados fora de Git. Inventário de40tabelas antes/depois; banco de teste isolado com dados sintéticos.
- [ ] Revisão por tarefa e revisão final independente com pacote imutável de diff. Resolver achados com testes de cobertura.
- [ ] Navegador desktop/mobile390/zoom200: home com listas extensas, serviço novo antes de proposta, painel global/contexto, consultas/drafts/confirmar/cancelar/retry, emails, campanhas sem envio.
- [ ] Suíte completa após estabilização. Teste local de voz sintética se modelos disponíveis; registrar limites de verificação real e disponibilidade dos provedores sem expor dados empresariais.
- [ ] Atualizar README/relatório de execução, commitar e push. Build imagem local sobre base já instalada; atualizar apenas app Docker, preservando schema/login/jobs/config. Verificar saúde, dados e arquivos; não merger na main sem solicitação ou autorização aplicável posterior.
