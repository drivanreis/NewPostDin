# Publicação multiplataforma

O pipeline mantém o texto narrativo do LinkedIn e uma variante curta (`short_social`) no rascunho. A revisão pelo Telegram oferece aprovação para LinkedIn, Bluesky ou ambos.

## Bluesky

Configure `BLUESKY_HANDLE` e `BLUESKY_APP_PASSWORD` no armazenamento local de configuração. Use uma App Password criada no Bluesky; não use nem registre a senha principal da conta. A publicação usa o protocolo AT e limita o texto a 300 caracteres.

## Recibos e repetição

Cada resultado é salvo em `posts.publication_status_json`, separado por rede, com status, identificador externo, erro sanitizado e horário. Se uma rede falhar depois de outra publicar, o rascunho permanece para nova tentativa; redes já registradas como publicadas são ignoradas na repetição.

Os testes automatizados simulam as respostas das plataformas e não publicam conteúdo externo.

## X

O X usa o OAuth 2.0 Authorization Code com PKCE já configurado pelo painel e pede `tweet.write` para publicação. O publicador renova o token expirado pelo refresh token salvo no estado privado e envia somente o texto formatado para `POST /2/tweets`.

A formatação do X remove links Markdown, URLs e domínios soltos, preservando os nomes depois de `Fonte:` ou `Fontes:`. O teto local é 280 caracteres após a limpeza. Esse sanitizador só roda no caminho X; LinkedIn e Bluesky recebem o texto deles sem esta remoção.
