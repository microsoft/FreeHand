<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme-header-dark.svg?v=bold-2">
    <img src="docs/assets/readme-header-light.svg?v=bold-2" alt="Freehand. Dê liberdade ao modelo!" width="640">
  </picture>
</p>

<p align="center">
  <a href="https://microsoft.github.io/FreeHand/"><img alt="Página do projeto" src="https://img.shields.io/badge/project_page-FreeHand-FF8A2A?style=for-the-badge&labelColor=0B0B0C"></a>
  <a href="https://arxiv.org/abs/2612.02442"><img alt="arXiv" src="https://img.shields.io/badge/arXiv-2612.02442-FF4A4A?style=for-the-badge&logo=arxiv&logoColor=white&labelColor=0B0B0C"></a>
  <a href="https://pypi.org/project/freehand-ai/"><img alt="PyPI" src="https://img.shields.io/pypi/v/freehand-ai?style=for-the-badge&logo=pypi&logoColor=white&labelColor=0B0B0C&color=0E9FD8"></a>
  <a href="pyproject.toml"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10+-D43DD0?style=for-the-badge&logo=python&logoColor=white&labelColor=0B0B0C"></a>
  <a href="LICENSE"><img alt="Licença MIT" src="https://img.shields.io/badge/license-MIT-3A78FF?style=for-the-badge&labelColor=0B0B0C"></a>
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.ja.md">日本語</a> · <a href="README.ko.md">한국어</a> · <a href="README.fr.md">Français</a> · <a href="README.es.md">Español</a> · <b>Português (Brasil)</b></p>
<p align="center"><sub>Esta é uma tradução. Em caso de divergência, prevalece a versão em inglês do README.</sub></p>

# Freehand

<!-- agentopt-series-line:start -->
> 🧭 **O Freehand faz parte da série AgentOpt**, que abrange os vários componentes de um sistema de agentes: [SkillLens](https://microsoft.github.io/SkillLens/) · [SkillOpt](https://microsoft.github.io/SkillOpt/) · [Resource2Skill](https://microsoft.github.io/Resource2Skill/) · [EnvOpt](https://microsoft.github.io/EnvOpt/) · [EvalOpt](https://microsoft.github.io/EvalOpt/) · **Freehand**. Conheça a [série AgentOpt](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series-line:end -->

<p align="center">
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/daily?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/392718?utm_source=trendshift-badge&utm_medium=badge&utm_campaign=badge-trendshift-392718" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/392718/weekly?language=Python" alt="microsoft%2FFreeHand | Trendshift" width="250" height="55"/></a>
</p>

**Um ambiente de execução para agentes de IA. Quem toma as decisões é o modelo.**

O Freehand oferece a um modelo de ponta uma descrição do ambiente de execução em cerca de 200 palavras,
uma única ferramenta (`bash`) e o controle do próprio contexto. Em cinco benchmarks com três famílias de modelos, comparamos o Freehand com o Codex,
o Claude Code, o Gemini CLI, o OpenCode, o Pi e o DeepSeek Harness.
O Freehand obteve a maior pontuação e o menor custo em todas as configurações que testamos.
Também foi o mais rápido, em média.

**Use o Freehand com um modelo de ponta.** Como o próprio modelo toma as decisões, os resultados dependem da
capacidade dele de fazer boas escolhas. Com modelos menos capazes, as ferramentas tradicionais ainda se saem
melhor (veja os [resultados](#resultados)).

[Início rápido](#início-rápido) · [Artigo](https://arxiv.org/abs/2612.02442) · [Como usar](docs/usage.md) ·
[Gateways](docs/gateway.md) · [Benchmarks](docs/benchmarks.md) · [Segurança](docs/security.md) ·
[Histórico de alterações](CHANGELOG.md)

> Versão alfa. **O Freehand não oferece um ambiente isolado (sandbox).** Os comandos do modelo são executados com
> as suas permissões, sem pedir confirmação. Para trabalhar com código em que você não confia, use um contêiner ou
> uma máquina virtual ([saiba como](docs/container.md)). Leia também o [modelo de segurança](docs/security.md).

<p align="center">
  <img src="docs/assets/readme-header-benchmarks.png" alt="Comparação entre o Freehand, as ferramentas dos fornecedores dos modelos, o OpenCode, o Pi e o DeepSeek Harness em cinco benchmarks com GPT-6-astra e Claude Opus 5.5. O Freehand teve a maior pontuação média (63,2%), o menor custo médio por tarefa (US$ 3,41) e o menor tempo médio normalizado por tarefa (31,7 minutos).">
</p>

## Novidades

- **[2026.12]** ⭐ Obrigado a todos que deram uma estrela ao Freehand! Conheça essas pessoas na [página de apoiadores](https://microsoft.github.io/FreeHand/stargazers/).
- **[2026.12]** 📄 Publicamos o [artigo sobre o Freehand](https://arxiv.org/abs/2612.02442) e disponibilizamos o pacote de código aberto `freehand-ai` no [PyPI](https://pypi.org/project/freehand-ai/).

## Instalação

Plataformas compatíveis: **macOS e Linux**. A interface de linha de comando (CLI) e a interface web também funcionam
no Linux via WSL2. **O suporte nativo ao Windows chegará em breve.** O aplicativo para desktop pode ser compilado
para macOS (Apple Silicon e Intel) e Linux (x64). Veja os detalhes em [desktop/README.md](desktop/README.md).

No macOS ou no Linux, execute:

```bash
curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh
```

Se preferir, instale pelo [PyPI](https://pypi.org/project/freehand-ai/) com Python 3.10 ou superior:

```bash
pip install freehand-ai
# Ou: uv tool install freehand-ai
```

Se o [uv](https://docs.astral.sh/uv/) ainda não estiver instalado, o script cuida disso primeiro. Em seguida,
instala o Freehand com uma cópia própria do Python 3.12. Se você já usa o uv, o comando equivalente é
`uv tool install --python 3.12 git+https://github.com/microsoft/FreeHand`.
Para atualizar o Freehand instalado pelo uv, execute `freehand update`. Para trabalhar no código do próprio
Freehand, consulte a seção [Desenvolvimento](#desenvolvimento).

## Início rápido

### Terminal

```bash
freehand login            # Entre com o ChatGPT (Plus ou Pro)
# Com uma chave de API, use freehand login openai ou freehand login anthropic
cd your/project           # Substitua pelo caminho do seu projeto
freehand                  # Inicia uma sessão interativa neste diretório
freehand -c               # Retoma a última sessão neste diretório
freehand -p "corrija o teste que está falhando"   # Sem interação: atividade em stderr e resumo final em stdout
freehand web              # Abre as mesmas sessões no navegador
```

Consulte [docs/usage.md](docs/usage.md) e [docs/config.md](docs/config.md) para ver todos os comandos, atalhos
de teclado, comandos iniciados por `/` e opções de configuração.

### Aplicativo para desktop (beta)

<p align="center">
  <img src="docs/assets/desktop-demo.webp" width="900" alt="O aplicativo do Freehand é aberto e exibe o logotipo animado. No projeto textkit, o usuário pede: ‘Adicione uma função word_count a textkit.py e inclua testes.’ O GPT-6-astra lê o código, adiciona a função e sete testes, executa os testes e informa que todos os 12 passaram.">
  <br>
  <sub>O GPT-6-astra no aplicativo para desktop, desde a abertura. Os 22 segundos de trabalho do modelo são exibidos em velocidade 2×.</sub>
</p>

O aplicativo para desktop é opcional. Ao lado da conversa, você pode consultar arquivos e alterações, usar o Git e
abrir um terminal. O aplicativo e a CLI compartilham sessões e configurações. Você pode começar uma sessão em um
e retomá-la no outro.

Os instaladores das versões preliminares ainda não têm assinatura digital. Estão disponíveis no
[GitHub Releases](https://github.com/microsoft/FreeHand/releases) para macOS com Apple Silicon (`.dmg` e `.zip`)
e Linux (`.AppImage`, `.deb` e `.rpm`). Como ainda não há versões para macOS assinadas e autenticadas pela Apple,
arraste **Freehand.app** para a pasta **Aplicativos** e remova o atributo de quarentena uma única vez, antes de
abrir o aplicativo:

```bash
xattr -cr /Applications/Freehand.app
```

Você também pode compilar o aplicativo a partir do código-fonte. Para isso, precisa do Node.js 22.12 ou superior
e do `freehand` instalado conforme as instruções da seção [Instalação](#instalação):

```bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand/desktop
npm install
npm run app        # Gera desktop/dist/mac-arm64/Freehand.app. Para executar sem compilar, use npm start
```

Entre na sua conta pelo aplicativo ou com `freehand login`. Veja mais em [desktop/README.md](desktop/README.md),
[docs/web-ui.md](docs/web-ui.md) e [docs/workbench.md](docs/workbench.md).

## A ideia por trás do Freehand

https://github.com/user-attachments/assets/ed6a45ba-9923-444d-b872-0a55e5368f16

Segundo a tese apresentada em *The Bitter Lesson* (A lição amarga), incorporar conhecimento humano a sistemas de
IA ajuda no início, mas, com o tempo, métodos mais gerais superam essa abordagem. Os ambientes de execução
tradicionais já trazem muitas decisões tomadas de antemão. O prompt orienta como abordar a tarefa, as ferramentas
e os limites de tempo determinam como agir, e a compactação automática define o que lembrar. Tudo isso antes
mesmo de o modelo conhecer a tarefa.

Essas escolhas ajudam os modelos menos capazes, mas acabam limitando os modelos de ponta. O Freehand segue
uma única regra: **dê ao modelo um shell, memória própria e um medidor de consumo. Deixe que ele decida o resto.**

<p align="center">
  <img src="docs/assets/harness-overview.png" width="900"
       alt="Ferramentas tradicionais (Codex, Claude Code, Gemini CLI, DeepSeek Harness, OpenCode e Pi) oferecem instruções detalhadas, mais de 20 ferramentas predefinidas, lembretes durante a execução e compactação automática ao atingir um limite fixo. O Freehand oferece uma descrição do ambiente em cerca de 200 palavras e uma única ferramenta, o bash. O modelo define os limites de tempo e decide o que descartar do próprio histórico.">
</p>

| Decisão | Ambiente de execução tradicional | Freehand |
|---|---|---|
| Como abordar a tarefa (estratégia) | Regras, fluxos de trabalho e lembretes em um longo prompt de sistema | Um prompt que apenas descreve o ambiente de execução, sem impor regras |
| Quais ferramentas usar (execução) | Dezenas de ferramentas predefinidas | Uma única ferramenta, o `bash`, com a qual o modelo cria o que a tarefa exige |
| Por quanto tempo executar um comando (execução) | Limites de tempo e intervalos de consulta fixos | O modelo define o tempo máximo de execução de cada comando e pode iniciar processos independentes em segundo plano |
| O que manter no contexto (memória) | Compactação automática ao atingir um limite fixo | O modelo gerencia o próprio contexto durante a execução |

A compactação automática é opcional e vem desativada. Se preferir usá-la, ative-a em **Settings → Context**
(Configurações → Contexto) ou no arquivo `config.json`. Veja [como configurar a compactação](docs/config.md#optional-context-compaction).
Com a opção desativada, o Freehand só gera um resumo em último caso, quando o conteúdo está prestes a
ultrapassar a janela de contexto. Assim, mesmo um modelo menor pode concluir o turno sem interrupção.
A implementação foi adaptada do [pi](https://github.com/badlogic/pi-mono).

Antes de começar a tarefa, o modelo recebe cerca de 350 tokens e tem acesso a uma única ferramenta. Ao fim de
cada turno, ele também vê os próprios indicadores de uso: tamanho do contexto, quantidade de tokens (incluindo
a parcela em cache), custo e tempo decorrido.

A interface que o modelo vê é simples de propósito. Já quem usa o Freehand tem à disposição um aplicativo para desktop (beta),
uma interface no navegador (`freehand web`) e outra no terminal. Você pode acompanhar a resposta em Markdown
à medida que ela é gerada, interromper a execução, retomar sessões, desfazer alterações por turno, trocar de
modelo, consultar o custo e o uso do contexto e exportar a conversa em HTML.
Com [`freehand acp`](docs/acp.md), editores e outros clientes locais também podem usar o mesmo agente via ACP v1.

## Resultados

Nas 11 configurações avaliadas, que combinaram cinco benchmarks com GPT-6-astra, Claude Opus 5.5 e Gemini 4 Carbon,
o Freehand obteve a maior pontuação e o menor custo em cada uma delas. Também teve o menor tempo médio por tarefa.
Em comparação com as ferramentas dos próprios fornecedores dos modelos, marcou 5,1 pontos a mais e custou 45% menos.
Também superou o OpenCode, o Pi, o DeepSeek Harness e o mini-swe-agent, que usa apenas o bash. Ao repetirmos os
testes lado a lado, nas mesmas máquinas e com os mesmos endpoints de API, as demais ferramentas levaram de 17% a
62% mais tempo que o Freehand.

| Benchmark | Modelo | Freehand (pontuação · custo por tarefa) | Ferramenta do fornecedor (pontuação · custo por tarefa) |
|---|---|---|---|
| Terminal-Bench 4 | GPT-6-astra | **57,1%** · **US$ 3,34** | Codex 54,6% · US$ 6,13 |
| | Claude Opus 5.5 | **61,9%** · **US$ 3,38** | Claude Code 54,9% · US$ 4,91 |
| | Gemini 4 Carbon | **57,1%** · **US$ 8,76** | Gemini CLI 49,5% · US$ 13,72 |
| Terminal-Bench Science | GPT-6-astra | **63,8%** · **US$ 8,54** | Codex 58,1% · US$ 12,99 |
| | Claude Opus 5.5 | **55,2%** · **US$ 8,16** | Claude Code 54,3% · US$ 12,86 |
| Agents' Last Exam | GPT-6-astra | **67,5%** · **US$ 2,06** | Codex 63,6% · US$ 4,64 |
| | Claude Opus 5.5 | **66,5%** · **US$ 1,20** | Claude Code 62,2% · US$ 2,29 |
| OSWorld 2.1 | GPT-6-astra | **76,2%** · **US$ 4,51** | Codex 68,3% · US$ 15,33 |
| | Claude Opus 5.5 | **80,1%** · **US$ 2,09** | Claude Code 74,9% · US$ 4,47 |
| AutomationBench | GPT-6-astra | **49,5%** · **US$ 0,61** | Codex 44,8% · US$ 0,89 |
| | Claude Opus 5.5 | **54,4%** · **US$ 0,19** | Claude Code 47,9% · US$ 0,27 |

Com modelos de menor capacidade, o resultado se inverte. No Terminal-Bench 4, as ferramentas dos próprios
fornecedores pontuaram mais que o Freehand com o GPT-6 Sol (Codex: 34,9% contra 29,2%), o Claude Sonnet 5.5
(Claude Code: 41,6% contra 34,9%) e o DeepSeek V4.1 Flash (DeepSeek Harness: 28,9% contra 23,8%). O Freehand
foi projetado para modelos de ponta. Se você usa um modelo menor, a ferramenta do próprio fornecedor pode ser
uma escolha melhor.

O artigo apresenta as demais comparações, os estudos de ablação e a análise dos resultados.
Veja em [docs/benchmarks.md](docs/benchmarks.md) como executar os benchmarks com o Freehand.

## Modelos e provedores

| Provedor | Como entrar na sua conta |
|---|---|
| OpenAI (padrão) | Use `freehand login` com um plano ChatGPT Plus ou Pro, ou `freehand login openai` com uma chave de API. |
| Anthropic | Execute `freehand login anthropic` e, em seguida, `freehand --provider anthropic`. |
| GitHub Copilot (experimental) | [Instale o SDK opcional](docs/copilot.md) e execute `freehand login copilot`. |
| Amazon Bedrock | Execute `freehand login bedrock` (Claude) ou `freehand login bedrock-openai`. Informe a chave de API do Bedrock e a região. |
| Azure OpenAI ou Claude no Microsoft Foundry | Execute `freehand login azure` ou `freehand login azure-claude`. Informe a chave de API, o recurso e a implantação. |
| Google Vertex AI | Execute `pip install 'freehand-ai[vertex]'` e `gcloud auth application-default login`. Em seguida, use `freehand login vertex` (Gemini) ou `freehand login vertex-claude` e informe o projeto. |
| Qualquer API de Chat Completions compatível com a OpenAI | `freehand --provider openai-chat --api-base <url> --api-key-env <VAR>` |
| Um gateway como o LiteLLM, para usar GPT, Claude e Gemini com uma única chave | Consulte [docs/gateway.md](docs/gateway.md). |

Use `/model` para mudar de modelo durante uma sessão. O provedor muda junto com o modelo.

## Segurança

O Freehand é uma ferramenta local que usa as suas permissões. Não há isolamento (sandbox) nem pedidos de aprovação.
Você define os limites do ambiente em que o Freehand é executado. Dentro desses limites, o modelo toma todas as decisões.

- Os comandos são executados em seu nome, com acesso aos seus arquivos, à rede, às suas credenciais e às variáveis de ambiente.
- Para trabalhar com código em que você não confia, use um contêiner ou uma máquina virtual. Veja [docs/container.md](docs/container.md).
- Trate o conteúdo dos repositórios como dados não confiáveis. O Freehand só carrega o arquivo `AGENTS.md` e as habilidades (*skills*) do projeto em pastas que você marcou como confiáveis.
- Não há telemetria. O Freehand se comunica apenas com o serviço do modelo e os servidores MCP que você configura. Nas interfaces web e de desktop, os links públicos nas respostas também carregam os ícones dos sites pelo serviço de favicons do Google. Veja [docs/security.md](docs/security.md).

A [documentação de segurança](docs/security.md) detalha o modelo de segurança, inclusive o recurso de desfazer
alterações, o acesso aos arquivos locais e a interface no navegador. Para comunicar uma vulnerabilidade, consulte [SECURITY.md](SECURITY.md).

## Desenvolvimento

```bash
git clone https://github.com/microsoft/FreeHand.git && cd FreeHand
uv sync --extra dev
uv run pyflakes src tests
uv run pytest -q
```

Consulte [CONTRIBUTING.md](CONTRIBUTING.md) e [AGENTS.md](AGENTS.md) para conhecer a estrutura do código e as
regras para propor alterações.

<!-- agentopt-series:start -->
## 🧭 Série AgentOpt

O Freehand faz parte da série **AgentOpt**, da Microsoft Research. Cada projeto aborda um componente de um sistema
de agentes: as habilidades do agente, os ambientes de treinamento, o avaliador de desempenho ou o ambiente de
execução. Os projetos estão em ordem de lançamento.

| Projeto | O que faz | Artigo | Código | Página do projeto |
|---|---|---|---|---|
| SkillLens | Estuda o que torna úteis as habilidades geradas pelo modelo, desde a experiência que lhes dá origem até a extração e o uso | [arXiv](https://arxiv.org/abs/2605.23899) | [Código](https://github.com/microsoft/SkillLens) | [Página do projeto](https://microsoft.github.io/SkillLens/) |
| SkillOpt | Treina habilidades reutilizáveis em linguagem natural para agentes cujos parâmetros permanecem fixos | [arXiv](https://arxiv.org/abs/2605.23904) | [Código](https://github.com/microsoft/SkillOpt) | [Página do projeto](https://microsoft.github.io/SkillOpt/) |
| Resource2Skill | Transforma tutoriais e materiais produzidos por pessoas em habilidades que os agentes podem executar | [arXiv](https://arxiv.org/abs/2606.29538) | [Código](https://github.com/microsoft/Resource2Skill) | [Página do projeto](https://microsoft.github.io/Resource2Skill/) |
| EnvOpt | Cria os ambientes de treinamento de que o agente precisa | [arXiv](https://arxiv.org/abs/2611.41901) | [Código](https://github.com/microsoft/EnvOpt) | [Página do projeto](https://microsoft.github.io/EnvOpt/) |
| EvalOpt | Aprimora avaliadores de tarefas abertas com base em feedback humano | [arXiv](https://arxiv.org/abs/2612.02431) | [Código](https://github.com/microsoft/EvalOpt) | [Página do projeto](https://microsoft.github.io/EvalOpt/) |
| **Freehand** (este repositório) | Fornece o ambiente de execução do agente e deixa as decisões a cargo do modelo | [arXiv](https://arxiv.org/abs/2612.02442) | [Código](https://github.com/microsoft/FreeHand) | [Página do projeto](https://microsoft.github.io/FreeHand/) |

Novos projetos estão a caminho. Conheça a [série AgentOpt](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series:end -->

## Como contribuir

Contribuições e sugestões são bem-vindas. Consulte [CONTRIBUTING.md](CONTRIBUTING.md).

## Como citar

Se o Freehand for útil para a sua pesquisa, cite o artigo a seguir:

```bibtex
@article{zeng2026freehand,
  title  = {Freehand: The Bitter Lesson Comes to Agent Harnesses},
  author = {Zeng, Zezi and Zhao, Yuke and Tian, Muzhao and Yang, Yifan and Dai, Qi and Liu, Bei and Qiu, Kai
            and Luo, Zhaoxin and Li, Ji and Fu, Rao and Castro, Carlos and Fu, Shengyu and Zhuang, Bohan
            and Zhu, Jihua and Luo, Chong},
  journal = {arXiv preprint arXiv:2612.02442},
  year   = {2026}
}
```

## Marcas comerciais

Este projeto pode conter marcas comerciais ou logotipos de projetos, produtos ou serviços. O uso autorizado de
marcas comerciais ou logotipos da Microsoft está sujeito às
[diretrizes de uso de marcas e identidade visual da Microsoft](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general)
e deve respeitá-las. O uso de marcas comerciais ou logotipos da Microsoft em versões modificadas deste projeto
não pode causar confusão nem sugerir que a Microsoft patrocina essas versões. O uso de marcas comerciais ou
logotipos de terceiros está sujeito às políticas dos respectivos titulares.

O Freehand não tem vínculo com a OpenAI, a Anthropic ou o Google, nem conta com o aval dessas empresas.
ChatGPT, Codex, Claude, Claude Code, Gemini e Gemini CLI são marcas comerciais de seus respectivos titulares
e são mencionados aqui apenas para indicar compatibilidade.

## Licença

MIT. Consulte [LICENSE](LICENSE).
