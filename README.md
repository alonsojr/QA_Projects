# Guardião Protheus v3

Monitor da fila do Movidesk: avisa **no Discord e num painel local** quando entra um ticket **novo, público e sem
responsável** que diz respeito ao Protheus (queda/infra, erro AdvPL, atualização/patch, ponto eletrônico, RH/eSocial),
e mostra o seu **placar de produtividade** (tickets resolvidos/fechados hoje, na semana e no mês).

O painel só abre no seu computador (`http://127.0.0.1:5000`). Nada é enviado a lugar nenhum além do Movidesk
(consulta) e do seu webhook do Discord (alertas).

## Instalação (Windows, só na primeira vez)

Coloque a pasta num lugar simples e **local**, fora do OneDrive/Área de Trabalho sincronizada (ex.: `C:\Guardiao`):
sincronizadores e antivírus podem travar os arquivos de histórico e de log.

Se o Windows avisar que o arquivo "veio da internet" (SmartScreen), clique em *Mais informações → Executar assim
mesmo* — ou, antes de extrair o `.zip`, clique nele com o botão direito → *Propriedades* → marque *Desbloquear*.

1. Instale o **Python 3.9 ou mais novo** (python.org). Se o instalador perguntar, marque *Add python.exe to PATH*.
2. Dê dois cliques em **`Instalar_Dependencias.bat`** (instala flask, requests e keyring).
3. Dê dois cliques em **`Ligar_Monitor.bat`**. Na primeira vez ele pergunta:
   - o **token da API do Movidesk** (normalmente em Configurações → Conta → Parâmetros → aba *Ambiente*; se você não
     tiver acesso a essa tela, peça ao administrador — é o mesmo token que a v2 já usava);
   - a **URL do webhook do Discord** (canal → Editar canal → Integrações → Webhooks → Novo webhook → Copiar URL);
   - o **seu e-mail no Movidesk** (o ideal) ou o seu **nome completo** igual ao cadastro — é com isso que o placar
     reconhece os *seus* tickets.

   A digitação do token e do webhook fica oculta: cole com o botão direito do mouse e aperte Enter.
4. O painel abre sozinho no navegador. Clique em **Ativar som e notificações** (o navegador exige esse clique).

**Vindo da versão 2?** Não precisa digitar nada de novo: ao ligar, o Guardião encontra o token, o webhook e o nome
que a v2 salvou, copia para o Gerenciador de Credenciais e avisa. Depois rode `Trocar_Credenciais.bat` uma vez e
responda **S** para apagar as cópias antigas em texto puro. O `historico_alertas.json` antigo não é necessário: se
vier junto e estiver vazio (`[]`), é ignorado; se tiver números de tickets, é aproveitado.

## Dia a dia

| Quero... | Faça |
|---|---|
| Ligar | `Ligar_Monitor.bat` (deixe a janela aberta; **Ctrl+C** encerra) |
| Trocar token/webhook/nome | `Trocar_Credenciais.bat` (Enter mantém o valor atual de cada campo) e, **depois, feche o Guardião e abra de novo** — ele só lê as credenciais ao iniciar |
| Ver o que aconteceu | pasta `logs` (arquivo `guardiao.log`; segredos nunca são gravados) |

**Painel:** cada ticket vem com etiquetas coloridas (o *assunto técnico* que disparou o alerta), a **idade** do ticket
(amarelo a partir de 15 min, vermelho a partir de 30 — configurável) e o link para abri-lo. Marque *Mostrar também os
tickets fora do filtro* para ver o que o filtro descartou e por quê. As faixas laranja no topo são avisos (Discord com
problema, consulta simplificada, fila no limite...); o aviso de *placar incompleto* aparece numa caixa amarela logo
abaixo do título do placar.

**Som e notificações:** o navegador só libera o som depois do clique em **Ativar som e notificações** (a cada vez que
a página é aberta). Abas escondidas ou janelas minimizadas por muito tempo são limitadas pelo navegador e podem atrasar
o aviso em até ~1 minuto: deixe o painel numa **janela própria, à vista**. O alerta do Discord não depende disso.

**Se o Discord cair:** o painel continua mostrando tudo. O Guardião tenta de novo (espera 30 s, 1, 2, 4 e, no máximo,
5 min entre as tentativas) e entrega os alertas pendentes quando o Discord voltar — não desiste enquanto o ticket
estiver na fila. Um webhook marcado como inválido é conferido de novo a cada 10 min.

**Primeira execução:** os tickets que já estão na fila são só registrados, sem alerta (evita uma rajada de mensagens).
Se o Guardião ficar desligado, ao religar ele avisa dos que chegaram nesse intervalo, entre os 50 tickets *Novo* mais
recentes (`tamanho_fila`) — até 10 mensagens individuais e, se houver mais, mensagens-resumo. Se o histórico de alertas
estiver ilegível, ele avisa no painel e volta a alertar o que está na fila (melhor repetir do que perder).

## Como o filtro decide

Um ticket só gera alerta se **(a)** citar o produto (`termos_produto`: Protheus, TOTVS, AdvPL, SIGAPON...) **e**
**(b)** citar ao menos um termo técnico de algum grupo. Os termos são comparados como **palavras inteiras**, sem
acento e sem diferenciar maiúsculas: `apo` não casa com "após", `rpo` não casa com "corporativo", `lock` não casa com
"block". O plural (`s`/`es`) só vale para termos de 5 letras ou mais.

Para ajustar, edite o **`config.json`** (Bloco de Notas, salvando em UTF-8) e reabra o Guardião:

* acrescente ou remova termos dentro de `grupos` (a ordem dos grupos é a prioridade);
* **medir antes de mexer:** coloque `"diagnostico": true` no `config.json` por alguns dias e abra o
  `diagnostico_filtro.csv` no Excel — ele lista cada ticket visto, se foi aceito ou descartado, o motivo e os termos.

## O que dá para ajustar no config.json

| Chave | Para quê |
|---|---|
| `discord_detalhe` | `completo` (cliente, solicitante e trecho do relato) ou `reduzido` (só nº, assunto, categoria, serviço, urgência, gatilho e link) |
| `sla_amarelo_minutos` / `sla_vermelho_minutos` | cores da coluna *Idade* |
| `url_base_movidesk` | endereço do seu Movidesk (links dos tickets) |
| `porta` | porta do painel (padrão 5000) |
| `intervalo_fila_segundos` | de quanto em quanto tempo consulta a fila (mínimo 20) |
| `tamanho_fila` | quantos tickets *Novo* a consulta traz (padrão 50, máximo 100). Se a sua fila costuma passar disso, o painel avisa e você aumenta aqui |
| `pausa_entre_paginas_segundos` | pausa do placar entre páginas (mínimo 6, para respeitar o limite da API) |
| `max_alertas_por_ciclo` | acima disso, os tickets vão num único resumo |
| `filtro_fila` | consulta da fila (padrão `status eq 'Novo'`; `baseStatus eq 'New'` não depende do idioma da conta) |
| `autenticacao` | `url` (padrão) ou `cabecalho` (token fora da URL; teste: se der erro 401, volte para `url`) |
| `filtro_extra_metricas` | avançado: reduz os tickets baixados para o placar (ex.: `owner/id eq 'SEU_ID'`; o id aparece abaixo dos cartões) |

O Movidesk limita a API a **10 requisições por minuto**; os padrões ficam bem abaixo disso (fila: 2/min; placar: no
máximo 6/min durante a atualização).

## Segurança e privacidade

* **Credenciais:** ficam no *Gerenciador de Credenciais do Windows* (criptografado, por usuário). A versão 2 guardava em
  texto puro nas variáveis de ambiente do Windows: ao detectar isso, o Guardião copia para o Gerenciador e, em
  `Trocar_Credenciais.bat`, **oferece apagar as cópias antigas** (mesmo que você só dê Enter em tudo). Programas que já
  estavam abertos continuam vendo as variáveis antigas até você sair do Windows e entrar de novo.
* **Logs e erros** nunca mostram token nem webhook (são mascarados, inclusive em mensagens de erro de rede).
* **Painel local protegido:** só responde para `127.0.0.1`/`localhost` (bloqueia "DNS rebinding"), com CSP estrita, e o
  texto dos tickets é sempre exibido como texto.
* **Discord = serviço externo.** No modo `completo` ele recebe nome do cliente, solicitante e os primeiros 250
  caracteres do relato. Se a política da empresa/LGPD não permitir, use `"discord_detalhe": "reduzido"` ou um canal
  corporativo. O Guardião informa o modo em uso ao iniciar.
* Não distribua o `historico_alertas.json`, a pasta `logs` nem o `diagnostico_filtro.csv` (são criados sozinhos; o
  CSV tem assuntos de tickets de clientes).

## Problemas comuns

| Mensagem / sintoma | O que fazer |
|---|---|
| "Faltam bibliotecas" | rode `Instalar_Dependencias.bat` |
| "A porta 5000 já está em uso" | o Guardião já está aberto em outra janela (ou mude `porta`) |
| "O Movidesk recusou o token (HTTP 401)" | `Trocar_Credenciais.bat` e **abra o Guardião de novo**; se persistir, teste `autenticacao` = `url` |
| "Discord: webhook inválido ou removido" | crie outro webhook, rode `Trocar_Credenciais.bat` e **abra o Guardião de novo** |
| "Consulta simplificada..." (faixa laranja) | o Movidesk recusou ler o relato do cliente; o Guardião tenta o formato completo a cada 30 min. Veja `logs\guardiao.log` |
| "A consulta devolveu 50 tickets 'Novo'..." | a fila passou do limite: aumente `tamanho_fila` (máximo 100) |
| "falha de certificado SSL" | a rede da empresa inspeciona HTTPS: peça ao TI o certificado raiz (ou instale `pip-system-certs`) |
| Placar mostra aviso "Nenhum ticket concluído... com responsável" | use seu **e-mail** em `Trocar_Credenciais.bat` |
| "Placar possivelmente incompleto" | a empresa tem muitos tickets concluídos no período: use `filtro_extra_metricas` |
| Chega alerta que não deveria / falta alerta que deveria | `"diagnostico": true` no `config.json` + ajustar `grupos`/`termos_produto` |
| Windows abre a Microsoft Store ao rodar `python` | instale o Python pelo python.org e marque *Add to PATH* |

Ao iniciar, o Guardião desliga o *modo de seleção* do console do Windows: assim, um clique na janela não pausa o
monitor. Para copiar mensagens, use o arquivo `logs\guardiao.log`.

## Testes (opcional)

`py -3 -m unittest discover -s testes -v` — rodam sem acessar o Movidesk nem o Discord (usam servidores falsos locais).

## Arquivos

`monitor.py` (programa) · `painel.html` (painel) · `config.json` (ajustes e termos) · `requirements.txt` ·
`Ligar_Monitor.bat` · `Trocar_Credenciais.bat` · `Instalar_Dependencias.bat` · `testes/` · criados sozinhos:
`historico_alertas.json`, `logs/`, `diagnostico_filtro.csv`.
