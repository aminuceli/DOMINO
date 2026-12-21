# 🁫 Dominó Brasileiro Online

Dominó multiplayer para celular: salas **1x1** ou **2x2**, regras brasileiras, placar, emojis e mensagens de zueira/raiva.

## Regras implementadas
- 28 pedras, **7 para cada** jogador.
- **1ª mão de cada partida:** começa quem tem a carroça de sena (6|6), jogando ela. (Se no 1x1 a 6|6 ficou no monte, vale a maior carroça.)
- **Demais mãos:** quem bateu começa com a pedra que quiser.
- **2x2:** parceiros sentam de frente (cadeiras 1 e 3 × 2 e 4). Sem pedra → passa automático.
- **1x1:** as 14 pedras que sobram ficam no monte, viradas. Sem pedra → o jogador **escolhe livremente** qual pedra comprar, até conseguir jogar. Monte vazio → passa.
- **Trancou:** ganha quem tiver menos pontos na mão (no 2x2, soma da dupla). Empate: ninguém marca.
- **4 mãos ganhas = 1 partida · 2 partidas (melhor de 3) = queda.**

Para mudar os números, edite o topo do `app.py` (`MAOS_PARA_PARTIDA`, `PARTIDAS_PARA_QUEDA`, `TEMPO_ENTRE_MAOS`).

## Testar no PC
```
pip install -r requirements.txt
python app.py
```
Abra `http://localhost:5000` em duas abas (ou no celular, pelo IP do PC na mesma rede).

## Publicar no Render (igual ao Bingo)
1. Crie um repositório novo no GitHub (ex.: `domino-online`) e envie **todos** os arquivos desta pasta, mantendo as pastas `templates/` e `static/`.
2. No Render: **New → Web Service** → escolha o repositório.
3. Configure:
   - **Runtime:** Python
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn -w 1 --threads 100 --timeout 120 app:app`
4. Criar. Em 2–3 minutos o link `https://SEU-NOME.onrender.com` está no ar.

(O arquivo `render.yaml` já tem essa configuração, caso prefira usar **New → Blueprint**.)

> ⚠️ Use **sempre 1 worker** (`-w 1`): as salas ficam na memória do servidor.
> No plano grátis o Render "dorme" depois de ~15 min sem uso; a primeira abertura pode demorar uns 50 s.

## Estrutura
```
app.py                  servidor + regras do jogo
templates/index.html    visual completo (HTML/CSS/JS)
static/socket.io.min.js biblioteca de tempo real (cliente)
requirements.txt        dependências
render.yaml             configuração opcional do Render
```
