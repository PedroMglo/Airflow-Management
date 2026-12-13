---
name: security-audit
description: Rever permissões, confiança e supply chain de uma mudança.
---

Parte do diff e identifica origem, dados não confiáveis e identidade em cada job. Revê tokens, mounts e locks. Usa gitleaks git --staged --redact e os relatórios existentes de pip-audit e Trivy. Confirma avisos upstream e prazos. Documenta evidência sanitizada e risco residual. Não emitas exceções.
