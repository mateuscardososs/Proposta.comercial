# Gestão operacional para Adilson

Estado: autorizado pelo usuário em 07/12/2026 para executar as recomendações da análise. Condição atendida antes de alterar a aplicação: checkpoint43ee9c0 enviado à branch codex/gestao-operacional.

## Resultado

Uma aplicação de gestão com home curta, cadastro manual de serviços, assistente global por texto/voz, operações financeiras confirmadas e comunicação organizada por ações. Preservar FastAPI/Jinja/SQLAlchemy, banco e originais, Kanban e serviço anterior à proposta. O usuário já aprovou a direção; não é necessária nova aprovação de planejamento.

## Home e serviços

Hoje apresenta até3 prioridades, até3 tarefas para hoje, até3 serviços e até3 cobranças/contas, com contagens e links para todas as listas. Nenhuma lista completa cresce dentro da home. Horários sugeridos/agenda completa ficam em página própria. Serviço não exige proposta: formulário Novo serviço na listagem, seleção de cliente, descrição/equipamento e registro inicial pelo serviço de domínio existente, com idempotência de formulário. Eventos técnicos e etapas administrativas mantêm suas regras.

## Assistente

Botão permanente “Falar com o assistente” no cabeçalho abre painel acessível, reutilizando chat/voz e a conversa ao navegar. Texto funciona se o microfone falhar. A rota antiga continua como compatibilidade ou redirecionamento seguro. Contexto de página envia apenas referências tipadas e verificadas; não constitui instrução nem autorização. Conteúdo de e-mail nunca autoriza executar uma ação.

Consultas e criação de tarefa/serviço existentes permanecem. Acrescentar consulta financeira, preparação/correção de conta a pagar/receber e preparação de baixa administrativa. Gravações exigem prévia, token e confirmação, com persistência idempotente e auditoria na mesma transação. Não executar pagamento bancário nem envio real por voz. Ambiguidades de contraparte, valor, tipo ou data precisam ser resolvidas. Datas relativas usam fuso configurado e são mostradas resolvidas. Preparar orçamento de serviço deve levar ao fluxo existente com cliente/objeto aproveitados e deixar claros os campos ainda pendentes; não afirmar criação ou geração de documento antes que ocorra.

O modelo não recebe acesso a shell ou SQL livre. Ferramentas usam serviços de negócio; consultas não precisam de confirmação. Não trocar provedor, ativar jobs ou enviar dados reais para testar IA. Configuração atual e saúde são coisas distintas: UI mostra processamento local/remoto com honestidade.

## E-mails, campanhas e navegação

E-mails: lista curta com remetente/assunto/resumo e ação; detalhe progressivo com campos e evidências, preservando confirmação e origem. Campanhas: etapas preparar conteúdo, selecionar público, revisar envio e acompanhar resultados; manter os mesmos controles de autorização, versão e confirmação. Nenhum envio ou geração remota durante testes. Navegação mantém todas as rotas úteis, apresentando áreas em termos de trabalho e sem fundir empresas automaticamente. Configuração técnica fica recolhida ou em administração.

## Verificação e entrega

Ensaiar dez situações com dados fictícios: resumo de hoje; nova tarefa; novo serviço antes da proposta; conclusão técnica; lembrete de cobrar; conta a pagar; conta a receber; baixa confirmada; orçamento de serviço; consulta de e-mail e preparação sem envio. Variações incluem ambiguidades, correção, cancelamento, repetição e falha. Banco real é inventariado e copiado antes do rollout; comparar linhas e originais após startup. Testes de voz devem distinguir mock, áudio sintético local e uso real de Adilson. Não alegar equivalência ilimitada ao Codex. Deploy no Docker existente, com login e jobs preservados. Commits e push da entrega após testes e revisão.
