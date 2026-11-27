# codex-imagens

Skill para o **Claude Code** gerar imagens pelo gerador nativo do **Codex CLI**, usando o **login do ChatGPT**. Não precisa de chave de API e não tem custo de API: o uso sai do limite do seu plano do ChatGPT.

Gera uma imagem ou um lote inteiro em paralelo, com imagens de referência e formato exato.

> Inspirada em [guilhermealvestech/codex-imagegen](https://github.com/guilhermealvestech/codex-imagegen). Esta versão foi reescrita para corrigir os problemas que apareceram no uso diário, principalmente no Windows.

## O que foi corrigido em relação à original

| Problema na original | Como ficou aqui |
|---|---|
| No Windows, o sandbox `workspace-write` trava a pasta temporária e o `asset.png` não é salvo (ou a limpeza dá erro) | Roda em `read-only` e lê a imagem direto de `~/.codex/generated_images/<thread>/` (respeita `CODEX_HOME`). A limpeza da pasta temporária nunca derruba a geração |
| Só procurava o Codex no `PATH` e no app do Mac | Procura `codex`, `codex.cmd`, `codex.exe`, o app do Mac e a pasta do npm no Windows |
| Prompt com acento quebrava no Windows (codificação cp1252) | Toda a conversa com o Codex é em UTF-8 |
| Uma imagem por vez, sem lote | `--batch jobs.json` com várias imagens ao mesmo tempo (`--parallel`) |
| Sem formato | `aspect` (1:1, 2:3, 3:2, 3:4, 4:3, 4:5, 5:4, 9:16, 16:9) com recorte centralizado exato |
| Referência em WEBP/GIF/BMP falhava | Converte para PNG antes de anexar |
| Falha temporária encerrava tudo | Até 3 tentativas por imagem, com espera crescente, e tempo limite de 15 min |
| Bateu o limite do plano e o lote seguia errando | Para o lote na hora, avisa e sai com código `2`. Ao rodar de novo, pula o que já foi feito |
| Recusa da moderação aparecia como erro genérico | Mensagem própria, sem repetir a tentativa à toa |
| Arquivo já existente bloqueava a geração | Pula por padrão. `--overwrite` gera de novo e guarda a versão antiga em `_old/` |
| Arquivo pela metade se o processo caísse | Grava num arquivo temporário e só no fim troca pelo nome final |

## Requisitos

- Python 3.9+
- Codex CLI: `npm i -g @openai/codex`, depois `codex login` → **Sign in with ChatGPT**
- Pillow: `pip install pillow` (para o recorte exato e para referências que não são PNG/JPEG)

## Instalação

Copie a pasta `skills/codex-imagens` para a pasta de skills do Claude Code:

- Windows: `%USERPROFILE%\.claude\skills\codex-imagens`
- Mac/Linux: `~/.claude/skills/codex-imagens`

Depois é só pedir ao Claude: *"gera essas 5 imagens pelo Codex"*.

## Uso direto

Uma imagem:

```bash
python skills/codex-imagens/scripts/generate.py "Farol ao amanhecer, névoa suave, cinematográfico, sem texto." -o saida/farol.png --aspect 16:9
```

Com referência (repita `-i` para cada uma e diga no prompt o papel de cada imagem):

```bash
python skills/codex-imagens/scripts/generate.py "Use o rosto da imagem 1 numa foto de estúdio, fundo cinza." -o saida/retrato.png -i ref/rosto.jpg --aspect 4:5
```

Lote (veja [`examples/jobs.json`](examples/jobs.json)):

```bash
python skills/codex-imagens/scripts/generate.py --batch examples/jobs.json --parallel 4
```

| Opção | O que faz |
|---|---|
| `--parallel N` | quantas imagens ao mesmo tempo (padrão 4) |
| `--only a,b` | roda só esses `id` do lote |
| `--overwrite` | gera de novo o que já existe (a versão antiga vai para `_old/`) |
| `--aspect` / `--quality` | valor padrão para quem não define no lote |
| `--retries N` | tentativas por imagem (padrão 3) |
| `--model` / `--reasoning` | modelo e esforço do agente do Codex (não do gerador de imagem) |

Cada execução de lote grava um registro em `<lote>.log.jsonl`.

### Códigos de saída

- `0`: tudo certo
- `1`: alguma imagem falhou (as outras foram salvas)
- `2`: o limite do plano do ChatGPT acabou e o lote parou. Espere o limite voltar e rode de novo
- `3`: problema de instalação (Codex não encontrado ou sem login do ChatGPT) ou lote inválido

## Dicas

- Texto pequeno dentro da imagem pode sair com letra errada. Use pouco texto e confira.
- Num mesmo lote, os rostos tendem a se repetir se cada prompt não descrever uma pessoa diferente.
- Se a moderação recusar, troque palavras ambíguas do prompt e rode só aquele item com `--only`.
- O script tira `OPENAI_API_KEY` do ambiente de propósito: a geração sempre usa o login do ChatGPT, nunca uma chave de API.

## English

Claude Code skill that generates images through the Codex CLI native image tool with your ChatGPT login (no API key). Single image or parallel batches, reference images, exact aspect ratios, retries, and a clean stop (exit code 2) when your plan's usage limit is reached. Works on Windows, macOS and Linux. See the usage examples above.

## Licença

MIT. Veja [LICENSE](LICENSE).
