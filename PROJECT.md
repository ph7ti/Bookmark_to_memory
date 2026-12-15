# Bookmark_to_memory — Diretriz do Projeto

Status: diretriz ativa, base para implementação.
Versão: 1.2 — 2026-12-15
Papel deste arquivo: fonte de verdade do produto. Toda decisão futura é comparada com ele; divergência exige atualização explícita deste documento, não decisão implícita no código.

---

## 1. Resumo

Bookmark_to_memory transforma favoritos de navegador em uma memória operacional pessoal: pesquisável, rastreável e capaz de produzir procedimentos que um harness externo pode executar.

A extensão de navegador lê os favoritos, o serviço local captura e preserva o conteúdo original, e uma IA local ou remota cataloga, relaciona e sintetiza esse material. O resultado é consultável e exportável em Markdown, com integração opcional a Obsidian.

A extensão orienta e produz roteiros. Ela não executa comandos e não acessa servidores.

## 2. O problema

Favoritos acumulam conhecimento que o usuário já avaliou criticamente, mas não consegue manter na memória. Hoje eles formam uma lista plana: sem contexto de por que foram salvos, sem relações entre si, sem distinção entre fonte confiável e page que envelheceu, e sem caminho para virar ação.

O custo aparece no momento da necessidade: "como resolvi isto?", "o que já li sobre esta tecnologia?", "qual era o procedimento para este serviço?".

## 3. Para quem e por quê

Uso pessoal, privado, de um único operador. Cada favorito foi escolhido após navegação e julgamento próprio.

O objetivo declarado pelo usuário: um "cérebro de backup" — poder esquecer detalhes conscientemente sem perder acesso ao raciocínio, às fontes e ao contexto já validados.

Compartilhar artefatos é possível, mas não é foco. Não há multiusuário, contas, permissões ou colaboração no escopo inicial.

## 4. O que o produto é e o que não é

É uma memória operacional composta por três camadas:

1. Fonte — o favorito, o conteúdo capturado no momento da coleta e a avaliação do usuário.
2. Conhecimento derivado — síntese, relações, tópicos, procedimentos e decisões.
3. Artefatos de uso — respostas com citação, planos de diagnóstico, roteiros de manutenção, planos de implementação.

Não é um leitor de favoritos, um agregador de links, um gerenciador de bookmarks nem um bot de operações.

### A metáfora do backup tem um limite

Backup implica poder recuperar o que foi guardado. Uma síntese não é backup; é compressão com perda. Por isso o produto guarda duas coisas separadas e nunca as confunde:

- o snapshot fiel do conteúdo original, imutável;
- a síntese, versionada, sempre marcada como interpretação.

Se o site sair do ar ou a página mudar, o snapshot continua sendo a evidência. A síntese nunca substitui a fonte.

## 5. Fronteira de responsabilidade

| Dentro da extensão e do serviço local | Fora, no harness externo |
|---|---|
| Ler favoritos | Validar procedimento em ambiente real |
| Capturar e preservar conteúdo | Executar comandos |
| Catalogar, relacionar, sintetizar | Monitorar e reverter |
| Gerar plano de diagnóstico | Coletar evidência do sistema |
| Gerar roteiro e especificação de skill | Interpretar o roteiro e agir |
| Receber relatório de execução | Produzir o relatório |

Consequência técnica: o produto nunca precisa de credenciais SSH, acesso a produção ou permissão de shell em servidor. Chaves de provedores de IA vivem apenas no serviço local, nunca no storage do navegador.

Consequência de linguagem: "skill" é o artefato que o harness executa. O que este projeto produz é a especificação do roteiro, mais o Markdown legível por humano. Os dois termos não são sinônimos e não devem ser usados como se fossem.

## 6. Casos de uso

1. Consulta — recuperar o que já foi lido, com fonte, data e contexto de coleta.
2. Diagnóstico — produzir hipóteses e um plano de coleta de evidência para um cenário descrito. O produto não vê logs, métricas nem configuração do servidor; ele organiza o conhecimento e o caminho de investigação, não conclui sobre um sistema que não observa.
3. Manutenção — montar roteiro de manutenção de servidor, com pré-condições, riscos, verificação e rollback.
4. Implementação — montar plano de implementação de um serviço, com referências às fontes avaliadas.

"Gerar base de conhecimento" não é caso de uso. É a função contínua do produto; os casos de uso são os quatro acima.

## 7. Arquitetura

Quatro componentes:

- Extensão de navegador — cliente de captura e consulta. Lê favoritos, mostra catálogo, abre busca, dispara operações. Não armazena a base, não guarda chaves.
- Serviço local — dono da base, da captura, da fila de processamento e das chaves. Roda na máquina do usuário.
- Camada de IA — provedores locais e remotos, escolhidos por operação.
- Consumidores — harness externo e vault Obsidian, ambos opcionais.

### Por que não só uma extensão

Storage de extensão é pequeno e o service worker de MV3 é efêmero. Não há SQLite, não há filesystem, não há processo longo para captura de milhares de páginas. Uma base com conteúdo extraído não cabe no navegador.

Por isso a extensão é cliente. A base vive no serviço local.

### Alternativas consideradas

- Extensão pura — descartada pela capacidade de armazenamento e pela impossibilidade de captura sustentada.
- Serviço sem extensão (importação de arquivo HTML de favoritos) — viável e mantida como caminho alternativo, sobretudo em mobile, mas perde a leitura incremental e a experiência de curadoria no navegador.
- Base inteiramente no vault Obsidian — descartada como fonte primária: sem schema, sem integridade, sem busca estruturada, sem histórico confiável.

## 8. Modelo de dados

Entidades conceituais, não schema final:

- Favorito — entidade canônica por URL normalizada, classe de privacidade, estado de captura e vínculo com grupos de duplicatas.
- Referência de origem (`bookmark_source_ref`) — vínculo de um favorito a um perfil de navegador ou importação HTML: `source_profile_id`, `browser_guid`, título, pasta, data de criação no navegador, `last_seen_at`, `removed_at`. Permite que dois navegadores ou uma importação mobile apontem para o mesmo Favorito sem duplicar a entidade canônica.
- Snapshot — cópia imutável do conteúdo capturado, endereçada por SHA-256 em Content-Addressed Store (CAS) comprimido em disco e indexada no SQLite com data, URL final, status/cabeçalhos HTTP relevantes e método de captura.
- Extração — texto limpo, hash exato do texto, assinatura SimHash, metadados, autor, data de publicação, tecnologias detectadas. Derivada do snapshot, nunca do site em tempo real.
- Grupo de duplicatas — conjunto de favoritos que apontam para o mesmo conteúdo, com uma fonte primária e espelhos.
- Tópico — agrupamento temático curado ou proposto por IA.
- Avaliação do usuário — por que foi salvo, confiança, o que ainda importa. Campo humano, nunca sobrescrito por IA.
- Síntese — resumo e relações, com proveniência e versão.
- Roteiro — procedimento versionado e imutável por versão, com `content_hash` (SHA-256 canônico), objetivo, fontes citadas, pré-condições, passos, riscos, rollback e verificação.
- Relatório de execução — resultado append-only vindo do harness, vinculado explicitamente a `(roteiro_id, roteiro_version, roteiro_hash)`: ambiente, passos executados, resultado por passo, desvios, correções e conclusão.
- Proveniência — modelo, provedor, quantização, versão do prompt, temperatura, data, hash da fonte e eventual consentimento explícito de override de privacidade.

Regra geral: dado humano é soberano; dado derivado é versionado e regenerável; dado de execução é anexado, nunca editado.

## 9. Pipeline

1. Coleta de favoritos e detecção de mudanças por GUID.
2. Normalização de URL e agrupamento de duplicatas.
3. Captura do snapshot, imutável.
4. Extração de texto e metadados.
5. Classificação e proposição de tópicos.
6. Síntese e relações, com citação por trecho.
7. Geração de roteiros sob demanda.
8. Ingestão de relatórios externos e atualização de estado de confiança.

Cada estágio é idempotente e retomável. Processar 5 mil favoritos não é uma operação única: é fila com orçamento, pausa e retomada.

## 10. Snapshot — a parte de backup

Decisão aprovada: capturar e armazenar a página "as is" é a forma confiável de backup, mesmo que o produto derivado seja o mais usado.

Regras:

- Endereçamento por hash do conteúdo (SHA-256) em armazenamento CAS em disco (`blobs/<sha256[:2]>/<sha256>.zst` ou `.gz`), mantendo no SQLite apenas metadados, referências verificáveis por hash e texto extraído: o mesmo conteúdo capturado duas vezes não duplica armazenamento nem infla o banco.
- Imutabilidade: snapshot nunca é sobrescrito. Nova captura gera novo snapshot.
- Guardar HTML original, texto extraído e metadados de resposta; captura visual opcional.
- Distinguir claramente data da página e data da captura.
- Política de acesso: respeitar robots.txt por padrão, com exceção explícita por domínio; ritmo limitado por domínio; captura HTTP do serviço local nunca envia cookies nem sessão do navegador; sem burlar paywall, login ou bloqueio técnico.
- Paywall, login, conteúdo apenas em JavaScript, bloqueio, página morta, grande demais e esquema não capturável (`file://`, `chrome://`, `about:`, `javascript:`) são estados válidos do modelo, não falhas a esconder.
- Captura manual via extensão (Etapa 7): para páginas `apenas_js`, o usuário pode enviar manualmente o snapshot da aba aberta sob ação explícita, registrado com método `browser_tab_manual`, sem coleta automática em segundo plano.
- Retenção: snapshot é pessoal e não redistribuível por padrão. Exportar base não exporta snapshot sem pedido explícito.

## 11. Deduplicação

URL não é identidade. A deduplicação usa três sinais:

- URL normalizada: sem parâmetros de rastreamento, fragmento, variação AMP, barra final ou diferença de host.
- Hash de conteúdo: hash exato (SHA-256) do texto limpo normalizado + assinatura SimHash sobre n-gramas para detectar quase-duplicatas (ex.: mesmo artigo republicado com cabeçalho/rodapé diferente) sem depender de IA.
- Links canônicos e alternativos declarados pela página.

O resultado é um grupo de duplicatas, com uma fonte primária e as demais como espelhos. A síntese ocorre por grupo, não por URL.

## 12. IA local e remota

Escolha do provedor é por operação, não global.

- Local: LFM2.5, LFM3 ou outro modelo servido por runtime compatível.
- Remoto privado: endpoint compatível com a API OpenAI no servidor do usuário.
- Remoto público: OpenAI, Anthropic, DeepSeek e equivalentes.

Roteamento por tarefa, com preferência local para extração e catalogação, e remoto para síntese ampla e raciocínio operacional complexo.

Ressalva registrada: a suficiência de modelos pequenos para catalogar é hipótese, não medição. Antes de fixar o catálogo como tarefa local, medir em conjunto de referência com gabarito: fidelidade de extração, acerto de classificação, taxa de saída estruturada válida e taxa de invenção. Modelo qualifica por tarefa.

## 13. Proveniência e versionamento

Toda saída derivada registra: modelo, provedor, quantização, versão do prompt, temperatura, data e hash da fonte.

Síntese não é sobrescrita. Regenerar cria nova versão; a anterior permanece consultável. Sem isso, não é possível comparar modelos nem saber por que uma resposta antiga parecia correta.

## 14. Estados de confiança

Todo procedimento carrega um estado explícito:

| Estado | Significado |
|---|---|
| bruto | fonte capturada, sem análise |
| sintetizado | IA produziu resumo ou roteiro, não revisado |
| revisado | o usuário leu e corrigiu |
| validado em execução | um relatório externo confirmou que funcionou |
| obsoleto | fonte ou prática envelheceu |

"Validado" só existe com relatório de execução cujo `(roteiro_id, roteiro_version, roteiro_hash)` corresponda exatamente à versão atual do roteiro. Nada dentro da extensão pode promover um roteiro a validado. Qualquer nova versão ou edição de um roteiro nasce sem herdar `validado em execução` (rebaixa para `revisado` ou `sintetizado` até nova execução confirmada).

## 15. Classes de privacidade

O conteúdo dos favoritos é público. O conhecimento derivado não é: ele revela infraestrutura, sintomas, hostnames, links internos, prioridades e hábitos.

Classes:

- público — conteúdo de site aberto.
- autenticado — depende de login; não capturar.
- interno — intranet, IP privado, hostname local.
- pessoal — notas do usuário, inclusive texto colado em favoritos.

Política é por classe, não global, aplicada como bloqueio rígido (*hard gate*) no roteador de IA — não como mero aviso visual:

- Classificação determinística pré-captura: hosts RFC1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), loopback (`localhost`, `127.0.0.0/8`, `::1`), link-local (`169.254.0.0/16`, `fe80::/10`), hostnames sem ponto e TLDs locais (`.local`, `.internal`, `.lan`, `.home`, `.corp`, `.localhost`) são classificados automaticamente como `interno`.
- Conteúdo `público` pode ir a provedor público.
- Conteúdo `interno` e `pessoal` fica restrito a provedores locais ou remoto privado por padrão; envio a provedor remoto público é recusado pelo roteador salvo consentimento explícito naquela operação, obrigatoriamente gravado no registro de `proveniencia`.
- Conteúdo `autenticado` não é capturado automaticamente pelo serviço local.

## 16. Saídas

Decisão aprovada:

- SQLite é o dono da base.
- Markdown é espelho gerado, de uma via.
- Obsidian é destino opcional, a partir do Markdown.
- Snapshot e derivações nunca são editados no vault como se fossem fonte.

Edição no Obsidian não volta automaticamente para a base. Se o usuário quiser promover uma edição, isso é uma importação explícita, registrada como dado humano, com o arquivo de origem identificado.

Formato canônico independente do destino: a base não depende de Obsidian, de Markdown nem de um provedor específico.

## 17. Contrato com o harness externo

O produto entrega:

- especificação de roteiro legível por máquina, validada por JSON Schema versionado (`roteiro.v1`, serializável em JSON ou YAML) com `content_hash` canônico;
- Markdown legível por humano gerado deterministicamente a partir do mesmo roteiro;
- índice de fontes e snapshots associados (com hashes verificáveis).

O harness devolve um relatório validado por JSON Schema versionado (`relatorio.v1`) com: identificador do roteiro, versão e `roteiro_hash`, ambiente, passos executados, resultado por passo, desvios, correções aplicadas e conclusão.

Sem esse retorno, a base envelhece e o estado de confiança vira ficção.

## 18. Plano de ação — inconsistências menores

Cada item traz a decisão que encerra a inconsistência e o critério que prova que ela foi resolvida.

| Item | Decisão | Critério de aceite |
|---|---|---|
| Dois donos da verdade | SQLite dono; Markdown e Obsidian são espelhos de uma via; importação de edição é explícita | Nenhum fluxo escreve na base a partir do vault sem registro de origem |
| Suficiência dos modelos locais | Medir antes de decidir; modelo qualifica por tarefa | Conjunto de referência com gabarito medido e registrado no projeto |
| Deduplicação só por URL | URL normalizada + hash de conteúdo + canônico | Grupo de duplicatas detecta mesmo texto em domínios distintos |
| Custo e latência | Fila com orçamento por execução, processamento incremental por hash, pausa e retomada | Simulação de custo antes de rodar lote; nenhuma execução excede o limite |
| Páginas inacessíveis | Estados explícitos: paywall, login, apenas JS, bloqueio, morta, grande demais | Favorito sem conteúdo tem estado, não ausência silenciosa |
| Múltiplos modelos | Proveniência obrigatória e versão por síntese | Duas sínteses do mesmo favorito são distinguíveis e comparáveis |
| Multi-dispositivo | Base única no serviço; navegadores enviam deltas idempotentes | Dois navegadores geram um favorito, não dois registros |
| Contexto móvel | v1 em navegador desktop; mobile entra por importação de arquivo de favoritos | Escopo móvel declarado, sem extensão móvel prometida |
| "Gerar base" como caso de uso | Reclassificado como função do produto | Documentação lista apenas os quatro casos válidos |
| Chaves de API no navegador | Chaves só no serviço local; extensão fala com o serviço | Nenhuma credencial de provedor no storage da extensão |
| "Skill" e "roteiro" como sinônimos | Vocabulário fixado: roteiro é a especificação; skill é artefato do harness | Glossário aplicado em documentação e interface |

## 19. Riscos conhecidos

- Snapshot não é arquivo perpétuo: sites mudam, conteúdo some e o backup depende de captura no momento certo.
- Qualidade do conhecimento depende da curadoria; favorito salvo sem contexto é fonte fraca.
- Base pessoal acumula contradição; sem estado de confiança e data, a contradição fica invisível.
- Busca textual recupera palavras, não intenção.
- Modelo pequeno erra em página com código, tabela e fórmula; extração ruim contamina toda a cadeia.
- Custo de processar acervo grande com modelo remoto é real e precisa de teto.
- Vínculo entre roteiro e execução é fraco por natureza: o harness pode executar uma versão diferente da revisada.
- Aspectos legais de guardar cópia integral de páginas de terceiros, mesmo para uso pessoal, exigem atenção; a captura respeita robots.txt e não redistribui snapshot.

## 20. Não-objetivos

- Não executar comandos, não acessar servidores, não guardar credenciais de infraestrutura.
- Não ser multiusuário, colaborativo ou com controle de permissões.
- Não ser serviço hospedado; roda na máquina do usuário.
- Não substituir gerenciador de favoritos nem sincronizar bookmarks entre navegadores.
- Não prometer diagnóstico de sistema que não observa.

## 21. Anti-objetivos

Falha mesmo se tecnicamente funcionar:

- produzir roteiro plausível sem fonte que o sustente;
- marcar como validado algo que nunca foi executado;
- perder a fonte e manter apenas o resumo;
- sugerir ação destrutiva sem rollback e sem verificação;
- transformar o acervo em lixo de links sem contexto de coleta.

## 22. Decisões técnicas fechadas para v1

Decisões aprovadas em 2026-12-14 e atualizadas em 2026-12-15 (v1.2):

- **Stack do serviço local e app desktop:** Python 3.12 (SQLite com FTS5, Pydantic v2, FastAPI, Uvicorn, HTTPX, Trafilatura, `pystray` + `tkinter` empacotáveis via PyInstaller para Linux e Windows).
- **Ponto de entrada principal:** executável desktop multiplataforma (Linux e Windows) rodando minimizado em **tray icon** com janela GUI apenas para configuração; a CLI `b2m` permanece disponível internamente para automação, harness e testes.
- **Distribuição da extensão (100% offline):** a extensão Chromium MV3 (portável para Firefox) é **embutida no executável desktop**, extraída automaticamente na inicialização já pareada e acompanhada de assistente guiado de 1 clique na GUI para carregamento no navegador (sem download separado). Importação de arquivo HTML de favoritos mantida como caminho alternativo.
- **Runtime local de IA e roteamento:** qualquer runtime compatível com a API OpenAI local (`llama.cpp`, Ollama, LM Studio), com perfis nomeados e roteamento independente por tarefa (`catalog` leve vs. `synthesis`/`roteiro` rico).
- **Formato canônico de roteiro e relatório:** JSON Schema versionado (`roteiro.v1`, `relatorio.v1`) em JSON/YAML + espelho Markdown gerado deterministicamente.
- **Estratégia de busca:** híbrida em fases — FTS5 (BM25 + filtros estruturados) + vetorial com Reciprocal Rank Fusion (RRF).
- **Comunicação extensão ↔ serviço local:** HTTP em loopback (`127.0.0.1`) — ou rede privada LAN (RFC1918) quando explicitamente habilitado na GUI — autenticado por **assinatura HMAC-SHA256 com chave compartilhada** injetada automaticamente pelo app desktop na extensão embutida (eliminando cópia manual de token), mantendo proteção de `Host` contra DNS rebinding e validação estrita de `Origin`. Chaves de provedores de IA continuam exclusivas do serviço local.

## 23. Glossário

- Favorito: bookmark importado do navegador.
- Snapshot: cópia imutável do conteúdo capturado.
- Extração: texto e metadados derivados do snapshot.
- Síntese: interpretação produzida por IA, com proveniência.
- Roteiro: especificação de procedimento executável por terceiros.
- Skill: artefato consumível por harness, gerado a partir de um roteiro.
- Estado de confiança: nível declarado de revisão e validação.
- Harness: sistema externo que executa e reporta.

## 24. Ordem de trabalho

1. Fundação: modelo de dados, estados de confiança, contrato de roteiro e de relatório.
2. Captura: snapshot imutável, normalização, deduplicação, estados de falha.
3. Catálogo e busca: indexação, tópicos, avaliação do usuário.
4. Síntese: provedores, roteamento, proveniência, versionamento.
5. Roteiros: geração, revisão humana, exportação.
6. Retorno: ingestão de relatório e atualização de confiança.
7. Interface: extensão como cliente, painel de curadoria e consulta.

Nenhuma etapa avança sem que a anterior tenha critério de aceite verificado.
