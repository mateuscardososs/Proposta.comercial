# CRM e Proposta Comercial

## Dados e arquivos

O módulo nativo usa FastAPI/Jinja/SQLAlchemy e o PostgreSQL existente. Empresas de prospecção ficam separadas do cadastro `clients`, com vínculo opcional confirmado por uma pessoa. Contatos não viram contatos promocionais. Cada linha migrada do SQLite conserva seu ID de origem e snapshot completo; correções posteriores não apagam esses snapshots.

O Compose monta `../local-data/adbalancas-8013/crm` em `/app/data/crm`. Originais ficam em `originals/`, com nome SHA-256, e prévias em `previews/`. A pasta deve ser privada e acessível pelo UID/GID definido em `.env.postgres.local`. Ela não é uma pasta pública nem deve entrar no Git.

## Migração de um CRM SQLite

Pare gravações no CRM antigo e obtenha um snapshot consistente usando a API `sqlite3.Connection.backup`. Copie a pasta `originals/` junto do snapshot. Faça backup do PostgreSQL e dos documentos antes de aplicar.

Na raiz do projeto, com dependências instaladas e `DATABASE_URL` no ambiente apontando explicitamente para o destino correto:

```bash
python -m scripts.migrate_crm_sqlite --source /caminho/snapshot/crm.sqlite3 --archive-dir /caminho/privado/crm/originals
python -m scripts.migrate_crm_sqlite --source /caminho/snapshot/crm.sqlite3 --archive-dir /caminho/privado/crm/originals --apply
```

O primeiro comando só confere e mostra contagens. O segundo cria apenas tabelas aditivas `crm_*` e importa em transação. Não altera propostas, clientes, usuários ou lançamentos. Repetir não duplica nem sobrescreve edições. Arquivo original ausente/divergente ou inconsistência de chaves interrompe a migração. Arquivos com hash verificado permanecem privados para reutilização se a transação falhar.

## Instalação local iniciada em 04/12/2026

Fonte Docker confirmada: `/Users/mateuscardoso/dev/pai/Proposta.comercial`, projeto Compose `propostacomercial`. O dashboard e a cópia em `pai 2` não participam desta integração.

Backup privado em `/Users/mateuscardoso/dev/pai/local-data/adbalancas-8013/backups/crm-integracao-20261204-231852`: volume PostgreSQL parado, dump lógico, snapshots SQLite, originais Excel, documentos e configuração. O banco antigo tinha 4 clientes, 9 propostas, 24 lançamentos e 32 tarefas; o CRM tinha 140 empresas e 133 contatos. A migração foi ensaiada em clone PostgreSQL e os valores das 34 tabelas preexistentes foram comparados por hashes antes/depois.

A imagem local de rollback é `propostacomercial-app:pre-crm-20261204`. Para o rollout local, a imagem foi construída sobre essa base já instalada, adicionando o código, as bibliotecas Excel e FileLock; o Dockerfile normal continua disponível para uma reconstrução completa.

Validação final em 05/12/2026: 984 testes passaram e 12 foram ignorados por condições opcionais da suíte existente. O navegador validou cadastro, contato, classificação, referência de serviço, interação com acompanhamento e vínculo confirmado em clone PostgreSQL; nenhuma chamada externa ou erro de página foi observado. A revisão independente aprovou os ajustes de integridade dos downloads e de trava multiplataforma. Não houve ensaio nativo Windows.

A página financeira preexistente arquiva lançamentos pagos elegíveis ao ser consultada, além do job periódico. Esse comportamento foi observado apenas no clone durante os testes; o efeito está registrado no backup separadamente. A migração compara as 34 tabelas originais no banco real antes/depois, sem consultar a página financeira nessa verificação.

## Restauração

Pare a aplicação antes de restaurar. Preserve também um backup do estado atual, para não perder trabalho posterior à integração. Nunca extraia um volume físico sobre um PostgreSQL em execução.

Para apenas reverter o código, restaure o Compose anterior do backup e a tag da imagem anterior. As tabelas CRM são aditivas; o app anterior não as usa. Para reverter os dados, restaure o dump em um banco separado e confira o resultado antes de trocar o destino. O arquivo físico permite recuperação offline usando a mesma versão principal PostgreSQL 16. A configuração privada e documentos estão no mesmo backup.

O CRM Flask e seus arquivos originais são mantidos para consulta/rollback. Depois da troca, use somente o CRM integrado para evitar duas bases divergentes.
