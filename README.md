# Mixamo Headless Sync

Script Python **100% headless** (sem navegador automatizado, sem mouse, sem Selenium/Playwright) e **zero dependências externas** para auditar animações `.fbx` locais e baixar automaticamente todas as animações faltantes do catálogo da **Mixamo** via API REST.

---

## Principais recursos

- **Zero dependências externas:** usa apenas a biblioteca padrão do Python (`urllib`, `json`, `argparse`, `pathlib`, `logging`).
- **Auditoria local + verificação de referências:** indexa arquivos `.fbx` locais com normalização de nome (`Standing Idle` == `standing_idle` == `standing-idle`) e verifica referências `.fbx` dentro de scripts Python do Blender.
- **Paginação completa do catálogo Mixamo:** busca todas as páginas de `Motion` e `MotionPack` (`limit=96`).
- **Exportação assíncrona com polling:** dispara o job em `POST /api/v1/animations/export` e acompanha em `GET /api/v1/characters/{id}/monitor` até `completed`.
- **Resiliência:** retry com backoff exponencial em erros `429`, `5xx` e falhas temporárias de rede (tanto nas chamadas da API quanto no download do `.fbx`).
- **Retomada segura e duplicatas:** pula arquivos já baixados e, com `--keep-duplicates`, mantém um `mixamo_manifest.json` para salvar variações com o mesmo nome usando sufixos `_2`, `_3`, etc.
- **Relatório JSON completo:** registra contagem local, referências ausentes, catálogo Mixamo, downloads concluídos e erros.

---

## Pré-requisitos

- **Python 3.10+** (compatível com Windows, Linux e macOS).
- Conta ativa na [Mixamo](https://www.mixamo.com/) para obter o **Bearer Token** da Adobe.

Nenhuma instalação via `pip install` é necessária.

---

## Como obter o token da Mixamo (`MIXAMO_TOKEN`)

1. Acesse [mixamo.com](https://www.mixamo.com/) e faça login com sua conta Adobe.
2. Abra o **DevTools** do navegador (`F12`).
3. Vá na aba **Network** (Rede) e filtre por `api/v1` (ou clique em qualquer animação).
4. Clique em uma requisição para `www.mixamo.com/api/v1/...`.
5. Em **Request Headers**, copie o valor do header `Authorization` (pode ser com ou sem o prefixo `Bearer ` — o script remove automaticamente se vier).

> **Segurança:** nunca faça commit do seu token no Git. Use variável de ambiente (`MIXAMO_TOKEN`), passe via `--token` ou salve em um arquivo local ignorado pelo `.gitignore` (`.mixamo_token`). O token da Adobe expira periodicamente; se aparecer erro `401 Unauthorized`, gere um novo.

---

## Como usar

### 1. Apenas auditar arquivos locais (sem acessar a Mixamo)
```powershell
python sync_mixamo_anims.py --audit-only
```

### 2. Comparar com o catálogo Mixamo sem baixar nada (`--dry-run`)
```powershell
$env:MIXAMO_TOKEN = "SEU_TOKEN_AQUI"
python sync_mixamo_anims.py --dry-run
```

### 3. Testar com um limite pequeno (ex.: 5 animações)
```powershell
python sync_mixamo_anims.py --token "SEU_TOKEN_AQUI" --output-dir ".\downloads" --limit 5
```

### 4. Baixar todas as animações faltantes (sem skin, 30 fps)
```powershell
$env:MIXAMO_TOKEN = "SEU_TOKEN_AQUI"
python sync_mixamo_anims.py --output-dir ".\downloads" --fps 30
```

### 5. Baixar incluindo variações com o mesmo nome na Mixamo
```powershell
python sync_mixamo_anims.py --output-dir ".\downloads" --keep-duplicates --report ".\relatorio.json"
```

### 6. Baixar incluindo malha do personagem (com skin) a 60 fps
```powershell
python sync_mixamo_anims.py --output-dir ".\downloads" --fps 60 --with-skin
```

---

## Parâmetros da linha de comando

| Flag | Padrão | Descrição |
|---|---|---|
| `--audit-only` | `false` | Apenas escaneia os `.fbx` locais e scripts do Blender, sem contactar a API da Mixamo. |
| `--token <TOKEN>` | `None` | Adobe Bearer token. Alternativas: variável `MIXAMO_TOKEN` ou arquivo `.mixamo_token`. |
| `--output-dir <DIR>` | `D:\Coagula\Refinados\animacoes\Mixamo_Sync` | Pasta onde os arquivos `.fbx` baixados serão salvos. |
| `--fps {24,30,60}` | `30` | Taxa de quadros (FPS) na exportação dos arquivos FBX. |
| `--with-skin` | `false` | Inclui a malha (skin) do personagem no FBX. Por padrão baixa apenas a animação (`skin: false`). |
| `--limit <N>` | `0` | Limita a quantidade máxima de animações baixadas na execução (`0` = todas). |
| `--dry-run` | `false` | Consulta o catálogo da Mixamo e gera o relatório do que falta, sem baixar arquivos. |
| `--keep-duplicates` | `false` | Baixa variações com títulos repetidos usando sufixos `_2.fbx`, `_3.fbx` e registra tudo no `mixamo_manifest.json`. |
| `--report <ARQUIVO>` | `...\scripts\mixamo_audit_report.json` | Caminho de saída do relatório JSON da execução. |
| `--verbose` | `false` | Ativa logs em nível `DEBUG`. |

---

## Ordem de resolução do token

O script procura o token nesta ordem:

1. Argumento `--token`
2. Variável de ambiente `MIXAMO_TOKEN`
3. Arquivo local `TOKEN_FILE` (`.mixamo_token`)

---

## Como o script funciona por dentro

```mermaid
flowchart TD
    A[Início] --> B[Escaneia .fbx locais e normaliza nomes]
    B --> C[Verifica referências .fbx em scripts Blender]
    C --> D{--audit-only?}
    D -- Sim --> E[Salva mixamo_audit_report.json e encerra]
    D -- Não --> F[Resolve MIXAMO_TOKEN]
    F --> G[Obtém character_id primário na Mixamo]
    G --> H[Pagina catálogo Motion e MotionPack]
    H --> I[Filtra animações ausentes localmente]
    I --> J{--dry-run ou nada pendente?}
    J -- Sim --> E
    J -- Não --> K[Para cada animação: busca gms_hash]
    K --> L[POST /animations/export - fbx7_2019]
    L --> M[Polling em /characters/id/monitor]
    M --> N[Download do .fbx com retry/backoff]
    N --> O[Atualiza mixamo_manifest.json se --keep-duplicates]
    O --> E
```

### Detalhes técnicos do export
- Formato fixo: `fbx7_2019`
- Redução de keyframes: `reducekf: "0"` (preserva todos os keyframes originais)
- `character_id`: busca automaticamente `/characters/primary`; se falhar, tenta `X Bot` ou `Y Bot`, ou o primeiro personagem da conta.
- Códigos de saída:
  - `0`: sucesso sem erros.
  - `1`: token ausente ou erro crítico ao acessar a API da Mixamo.
  - `2`: execução concluída, mas com um ou mais erros pontuais de download (listados em `errors` no relatório JSON).

---

## Estrutura dos arquivos gerados

### Relatório (`mixamo_audit_report.json`)
```json
{
  "local_fbx_count": 120,
  "local_unique_names": 115,
  "project_references_count": 48,
  "missing_project_references": [],
  "glb_banks": ["anims_common.glb"],
  "mixamo_catalog_count": 2500,
  "missing_from_local": ["Zombie Walk"],
  "downloaded": ["D:\\...\\Zombie Walk.fbx"],
  "errors": []
}
```

### Manifesto (`mixamo_manifest.json`, com `--keep-duplicates`)
Mapeia cada `product_id` da Mixamo ao nome de arquivo salvo localmente, garantindo que reexecuções não baixem o mesmo ID duas vezes mesmo quando a Mixamo possui vários produtos com o mesmo nome:

```json
{
  "c9c8c5e2-0000-0000-0000-000000000000": "Slash.fbx",
  "a1b2c3d4-0000-0000-0000-000000000000": "Slash_2.fbx"
}
```

---

## Adaptando para outro projeto

No topo de `sync_mixamo_anims.py`, você pode ajustar os caminhos padrão:

```python
PROJECT_ROOT = Path(r"D:\Coagula\Coagula World")
BLENDER_TOOLS_DIR = PROJECT_ROOT / "tools" / "blender"
PUBLIC_ANIMS_DIR = PROJECT_ROOT / "public" / "assets" / "anims"
LOCAL_ANIM_ROOTS = [
    Path(r"D:\Coagula\Refinados"),
    Path(r"D:\Coagula\Brutos"),
]
DEFAULT_OUTPUT_DIR = Path(r"D:\Coagula\Refinados\animacoes\Mixamo_Sync")
DEFAULT_REPORT_PATH = PROJECT_ROOT / "scripts" / "mixamo_audit_report.json"
TOKEN_FILE = PROJECT_ROOT / "scripts" / ".mixamo_token"
```

Se as pastas padrão não existirem na sua máquina, o script apenas registra um aviso (`warning`) e continua funcionando normalmente com `--output-dir` e `--report` passados via CLI.

---

## Avisos importantes

- **Respeite os termos de uso da Adobe / Mixamo** e evite abusar de requisições em paralelo. O script executa os downloads de forma sequencial justamente para ser estável e respeitar limites de taxa (`429`).
- **Não suba os `.fbx` baixados** nem o `.mixamo_token` em repositórios públicos.
