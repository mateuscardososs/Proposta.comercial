# Integração CRM + Proposta Comercial

Autorização: usuário aprovou integração e preservação dos bancos em 04/12/2026. Instalação de referência: Docker propostacomercial; fonte real /Users/mateuscardoso/dev/pai/Proposta.comercial. Trabalho isolado em .worktrees/crm-integration. Não usar a cópia pai 2 nem o dashboard de produção.

## Objetivo e arquitetura

FastAPI/Jinja/SQLAlchemy/PostgreSQL existentes permanecem como aplicação principal. Módulo comercial nativo em /web/crm, com suas empresas de prospecção e vínculo opcional explícito a clients. Nenhum cliente, proposta, serviço, usuário, lançamento ou documento existente é substituído. O CRM SQLite é importado em tabelas novas; seus arquivos originais e JSONs são preservados. O app antigo e seu banco permanecem disponíveis para rollback.

## Restrições

- Não unir empresas automaticamente por nomes, e-mails ou CNPJ. Apenas mostrar candidatos e oferecer vínculo confirmado a cliente existente.
- Preservar os 140 registros de empresas, 133 contatos, classificações, origens, observações, importação original e auditoria do SQLite. Repetir a migração não duplica registros nem desfaz correções posteriores.
- Contatos CRM são separados de contatos promocionais: nenhuma importação concede consentimento ou habilita envio.
- Não enviar mensagens, consultar Yahoo, Gemini ou outros serviços com dados da empresa. Jobs de sincronização e arquivamento desativados durante o rollout.
- Novas tabelas aditivas; testar SQLite temporário e PostgreSQL clone. Inventário e hashes dos dados antigos iguais antes/depois.
- Backup offline do volume PostgreSQL parado, backup lógico validado em clone, snapshot SQLite, documentos e configuração privada em pasta ignorada fora do código.

## Contrato de dados

Arquivo app/crm/models.py importa Base de app.db, e define:
- CRMCompany em crm_companies: id, client_id nullable UNIQUE FK clients.id RESTRICT; source_company_id nullable UNIQUE; todos os campos textuais do SQLite companies (name,trade_name,cnpj,segment,city,state,status,source,notes,last_contact,next_action,follow_up_date,original_json,reviewed_at,created_at), import_id FK crm_imports.
- CRMContact em crm_contacts: id, company_id FK crm_companies; source_contact_id nullable UNIQUE; name,role,email,phone,whatsapp,validation,notes,source.
- CRMImport em crm_imports: id, source_import_id nullable UNIQUE, checksum UNIQUE,filename,created_at,row_count.
- CRMInteraction em crm_interactions: id, company_id,source_interaction_id nullable UNIQUE,kind,date,notes,next_action,follow_up_date,created_at.
- CRMProposal em crm_proposals: id,company_id,source_proposal_id nullable UNIQUE,kind,number,date,description,amount_cents nullable,status,notes. Preserva eventual proposta legada sem adulterar propostas técnicas existentes.
- CRMAudit em crm_audit: id,company_id,source_audit_id nullable UNIQUE,event,changes_json,created_at.
Manter datas e JSONs como strings na origem legada para importação sem perda. IDs fonte nunca substituem IDs de clients/proposals existentes. app/crm/domain.py tem STATUSES,VALIDATIONS,PROPOSAL_STATUSES,INTERACTION_KINDS,today(),validate_date(),money(),extract_emails(),warnings_for(), aproveitados do CRM existente.

## Tarefas e responsabilidades

1. Dados: criar modelos acima e serviços app/crm/service.py, app/crm/legacy.py. Função migrate_sqlite(session, sqlite_path:Path, archive_dir:Path)->dict faz SELECT read-only e insere apenas fontes ainda não importadas; transação no chamador. Snapshot de cada linha de origem e cópia integral de arquivos; não sobrescrever existentes. create_company(session,values:dict)->CRMCompany e record_audit(session,company_id,event,before=None,after=None) para uso pelas rotas. Testes em tests/test_crm_legacy.py e tests/test_crm_service.py. Não editar app/main.py, app/models.py ou templates.
2. Web: app/crm/routes.py e templates_web/crm/*, CSS local opcional. Telas /web/crm (painel), /web/crm/companies (busca e filtros), /web/crm/review, ficha/edição/cadastro de empresas, contatos e propostas legadas, interações, vínculo humano com Client. Ficha mostra propostas e serviços existentes quando vinculada; links para gerar proposta técnica no fluxo existente. Preservar 8 classificações e A revisar, classificação sempre explícita. Formulários têm origem verificada e usam autenticação existente. Testes tests/test_crm_web.py. Não editar arquivos de dados/migração.
3. Excel: app/crm/excel.py e app/crm/import_routes.py + templates_web/crm/import*.html. Portar fluxo existente local com duas abas, mapeamento, cabeçalho selecionável, prévia paginada, tokens de arquivo+revisão, confirmação, checksum idempotente, avisos, originais e empresas sem e-mail. Não importar Flask. Usa contratos de modelos e domínio; gravar via SQLAlchemy. app/crm/import_routes.py expõe router com prefixo /web/crm/import. Testes tests/test_crm_excel.py. Parser sem acesso externo. Adicionar openpyxl==3.1.5 e defusedxml==0.7.1 a requirements.txt.
4. Orquestração: root faz backups, registro de modelos/rotas no app.main, menu Comercial, links nas fichas de clientes, jobs controlados, deploy Docker e migração validada. Não tocar dados reais até revisão e clone passarem.

## Verificações e rollout

- Cada worker escreve testes antes do código, roda os próprios testes com TMPDIR exclusivo para evitar colisão no conftest legado, e não faz commit enquanto houver trabalho de outro worker no mesmo índice.
- Root roda suíte completa, revisão independente, navegador com dados fictícios e clone real sem integrações externas; confere hashes e vínculos de tabelas preexistentes.
- Commit da integração apenas com fonte/testes/docs. Merge local na branch original sem tocar .DS_Store preexistente.
- Backup final, migração transacional/idempotente no PostgreSQL original, app atualizado com autenticação preservada. Conferir 140 empresas,133 contatos e classificações originais; desativar CRM antigo só após validação, sem remover banco/container. Não enviar campanhas.

## Execução e evidências

Implementação concluída nas três frentes. Migração ensaiada em clone PostgreSQL, snapshots das linhas e originais SHA-256 conferidos. Revisões independentes de dados, Excel e integração corrigiram integridade de chaves SQLite, recuperação de originais, prévia efetiva, e-mails malformados, lock multiplataforma e download com validação dos bytes. Suíte final em 05/12/2026: 984 passed, 12 skipped. Navegador no clone validou gravações completas, vínculo manual e mobile sem overflow, erro ou chamadas externas. O efeito de arquivamento da página financeira legada no clone foi documentado separadamente; o banco original permanece referência para a comparação antes/depois do rollout.

Backup privado: /Users/mateuscardoso/dev/pai/local-data/adbalancas-8013/backups/crm-integracao-20261204-231852. Snapshot final do CRM conserva 140 empresas,133 contatos,1 importação,240 auditorias. Procedimento operacional em docs/crm-integracao.md.
