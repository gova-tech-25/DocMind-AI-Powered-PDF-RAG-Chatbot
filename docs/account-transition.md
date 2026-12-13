# Account transition

The default frontend shows the transition notice at `/`, `/login`, `/register`, `/chat`, `/chat/:chatId`, `/documents`, and `/settings`. These URLs stay in place. Other paths retain the existing not-found page.

The transition clears the three storage keys used by DocMind's account client and preserves theme and other browser storage. Anonymous frontend migration remains in R7.

The backend has retired the account authentication, chat, message, document, and query routes. Anonymous access uses the existing session routes, including CSRF checks for mutations. Existing MongoDB collections, account documents and vectors stay on disk under their existing retention rules.

The approved replacement suite verifies anonymous SSE through trusted HTTPS with request-correlated browser EOF, ASGI and ingress evidence. The historical Chromium completion uncertainty remains a public-release verification item for R7 and R9.
