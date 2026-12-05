# Visual claro e revisão guiada — AD Balanças

Estado: aprovado pelo usuário em 05/12/2026, opção “Visual claro e revisão guiada (recomendado)”.

## Público e resultado

Pessoas mais velhas que usam o sistema interno para consultar clientes, propostas, serviços e compromissos. A tela deve permitir identificar onde estão, ler sem esforço e reconhecer a ação seguinte. A apresentação permanece profissional e adulta.

Foram considerados três caminhos: visual claro com revisão guiada (aprovado); ajuste apenas cosmético (menor ganho no fluxo); interface compacta com vários registros (mais informação simultânea). A opção aprovada muda a apresentação compartilhada e simplifica a revisão, preservando todos os módulos e o banco.

## Direção visual

“Operação clara”: azul institucional de instrumentos, branco de documentos, grafite para texto, cinza suave de bancada e âmbar para alertas. Referências do domínio: precisão, calibração, visita técnica, histórico e acompanhamento. A assinatura é uma marca vertical discreta que orienta a atenção, presente no menu ativo, cabeçalho do CRM, ação prioritária, registro em revisão e avisos. Cor comunica ação ou situação.

- Corpo de texto 18 px, entrelinha 1,6; dados de tabelas e menu no mínimo 16 px, textos auxiliares no mínimo 16 px quando fazem parte da tarefa. Títulos de página em torno de 32 px, com quebra natural no celular.
- Família local legível, Aptos/Segoe UI/Arial, sem baixar fontes. Hierarquia por peso e espaçamento.
- Botões e campos com altura mínima de 48 px e rótulos visíveis. Primário azul; secundário branco com contorno; alertas acompanhados de texto.
- Fundo claro, cartões brancos com espaço interno de 24 px, bordas leves e sombra discreta. Espaçamento em múltiplos de 4 px.
- Menu lateral com nomes visíveis, estado atual inequívoco e botão “Menu” identificado. Drawer móvel mantém teclado, Esc e retorno de foco; nenhuma função depende apenas de ícone ou mouse.
- Foco de teclado forte e visível. Suporte a zoom de 200%, telas de 390 px e redução de movimento.

## Telas e escopo

Estilo compartilhado em todas as páginas que herdam `base.html`: navegação, títulos, botões, campos, filtros, tabelas, avisos, etiquetas e cartões. Login acompanha essa legibilidade. Aplicação continua FastAPI/Jinja/SQLAlchemy/PostgreSQL.

Painel CRM: resumo com indicadores legíveis, próximo passo “Revisar contatos” destacado, atalhos secundários organizados e situações exibidas como contagens legíveis, sem uma massa de botões iguais. Lista de empresas mantém busca e filtros. Formulários mantêm rótulos, campos e validações.

Revisar contatos: uma empresa por vez, com três etapas visuais “Conferir dados”, “Escolher situação” e “Salvar”. Nome, e-mail, observações e origem destacados; conteúdo original continua acessível. Classificação inicialmente vazia e sempre escolhida por uma pessoa. Botão “Salvar e revisar a próxima” grava apenas a classificação atual; a próxima empresa continua pendente. A confirmação deve ser real, proveniente de uma gravação bem-sucedida e exibida uma vez. Exibir quantas empresas faltam, atalhos para ficha/lista e um estado de fila concluída. Corrigir classificação pela ficha continua possível. Concorrência preserva o retorno 409 quando outro operador já revisou.

## Dados e limites

Sem migração de banco, exclusão de dados, novos serviços externos, envio de mensagens ou reativação de jobs. Preservar autenticação, rotas comerciais, arquivos originais, snapshots e regras de negócio. Revisão guiada pode mudar apenas a paginação da consulta e o feedback pós-save. A lista geral permanece paginada independentemente da revisão. A alteração `.DS_Store` preexistente pertence ao usuário.

## Verificação

Testes de comportamento para revisão singular, gravação explícita, próximo registro ainda pendente, feedback pós-save, repetição/stale e retorno à revisão após editar ficha. Testes de contratos web e autenticação. Navegador com dados sintéticos: desktop, 390 px, zoom de 200%, teclado, menu móvel, formulários, fila concluída, cores de estado e ausência de requisições externas. Comparar o banco real antes/depois do deploy por contagem e hash das linhas. Consultas financeiras com efeitos de arquivamento devem ser testadas apenas no clone.

Critérios de leitura orientados pelas fontes oficiais: [W3C e pessoas mais velhas](https://www.w3.org/WAI/older-users/), [contraste de texto de 4,5:1](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html) e [ampliação a 200%](https://www.w3.org/WAI/WCAG22/Understanding/resize-text.html). A meta de controles de 48 px é uma decisão deste projeto. Estes testes não equivalem a uma certificação completa de acessibilidade.
