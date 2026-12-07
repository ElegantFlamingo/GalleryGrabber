# GalleryGrabber

Organizador e visualizador desktop moderno para coleções locais e downloads via `gallery-dl`, construído em **Python + PySide6 + SQLite**.

## Principais Recursos
- **Biblioteca & Explorador de Pastas:** gerenciamento de galerias internas e pastas externas vinculadas, subpastas físicas reais, drag & drop não bloqueante com barra de progresso, seleção múltipla e exclusão segura via **Lixeira do sistema**.
- **Navegação Completa por Teclado:** `Escape`, `Backspace` e `Alt+↑` para subir níveis, setas / `Home` / `End` para navegar, `Enter` para abrir, `F2` para renomear pastas/subpastas/mídias, `F5` para atualizar, `Ctrl+Scroll` ou `P / M / G` para ajustar tamanhos em todas as abas e `F1` / `?` para ver todos os atalhos.
- **Visualizador Integrado (Imagens, GIFs e Vídeos):** zoom/pan/rotação, prefetch automático da próxima imagem, filmstrip sob demanda, controles VLC-style (loop A–B, captura de quadro, velocidade) e slideshow aleatório O(1).
- **Tags, Busca Global & Novidades:** busca instantânea por `#tag`, `-excluir`, tipo, favoritos, não vistos e menu de contexto com ações em lote.
- **Detector de Duplicatas:** busca em segundo plano com progresso e cancelamento imediato, detecção exata (hash parcial) e visual (dHash 64-bit em imagens e vídeos), filtro por tipo de arquivo, cards visuais em grade e comparação lado a lado.
- **Auto-Update via GitHub Releases:** verificação automática/manual em *Configurações → Geral → Atualizações* com suporte a `git pull --ff-only`.

## Requisitos & Execução Local
- Python 3.11+ com `PySide6` e `gallery-dl` (e `ffmpeg` no `PATH` para thumbnails de vídeo).

```bash
python3 -m gallery_grabber
```

## Configuração de Atualizações (`.env`)
Copie `.env.example` para `.env` (opcional) ou configure diretamente em **Configurações → Geral → Atualizações (GitHub)**:

```env
GALLERYGRABBER_UPDATE_REPO=seu-usuario/GalleryGrabber
```

## Testes
```bash
pytest -q
```
