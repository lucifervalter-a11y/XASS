<?php declare(strict_types=1); ?>
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#000000"><meta name="color-scheme" content="dark">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="XASS">
<link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" sizes="180x180" href="/assets/xass-app-icon-180.png">
<title>XASS</title>
<script src="/assets/miniapp-network.js?v=0140"></script>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<link rel="stylesheet" href="/assets/miniapp-core.css?v=0100">
<link rel="stylesheet" href="/assets/miniapp-control-center.css?v=0160">
<link rel="stylesheet" href="/assets/miniapp-music.css?v=0170">
<link rel="stylesheet" href="/assets/miniapp-hermes.css?v=0171">
<link rel="stylesheet" href="/assets/miniapp-themes.css?v=0170">
<link rel="stylesheet" href="/assets/miniapp-studio.css?v=0223">
<link rel="stylesheet" href="/assets/miniapp-inbox.css?v=0225">
<link rel="stylesheet" href="/assets/miniapp-archive.css?v=0221">
<script>
(function(){try{var t=localStorage.getItem('xass_theme')||'cyber';document.documentElement.setAttribute('data-theme',t);var a=localStorage.getItem('xass_accent');if(a&&/^#[0-9a-f]{6}$/i.test(a)){document.documentElement.style.setProperty('--user-accent',a);document.documentElement.style.setProperty('--user-accent-soft',a+'d0');document.documentElement.style.setProperty('--user-accent-glow','0 0 24px '+a+'66');}}catch(e){}})();
</script>
</head>
<body>
<div class="screen" id="gate"><div class="loader" id="loader"><div class="spin"></div><span>Подключение к XASS…</span></div><div class="login" id="login"><img src="/assets/xass-app-icon-512.png" alt="XASS"><h1>XASS</h1><p>Войдите Telegram-аккаунтом владельца, чтобы управлять системой с iPhone и рабочего стола.</p><div class="widget" id="telegramWidget"></div><button class="btn primary passkey-login" id="passkeyLoginBtn">Войти с Face ID / Passkey</button><div class="ios-help">На iPhone после входа: «Поделиться» → «На экран Домой». XASS откроется как отдельное приложение.</div></div><div class="deny" id="deny"><h2 id="denyTitle">Нет доступа</h2><p id="denyText">Не удалось подключиться.</p><button class="btn" id="retryBtn">Повторить</button></div></div>
<div class="screen confirm-screen" id="confirmScreen" role="dialog" aria-modal="true" aria-labelledby="confirmTitle"><div class="confirm-card"><h2 id="confirmTitle">Подтвердите действие</h2><p id="confirmText"></p><div class="confirm-actions"><button class="btn" id="confirmCancel">Отмена</button><button class="btn danger" id="confirmYes">Продолжить</button></div></div></div>
<div class="screen crop-screen" id="cropScreen" role="dialog" aria-modal="true" aria-labelledby="cropTitle"><div class="crop-card"><h2 id="cropTitle">Кадрирование аватара</h2><p class="row-sub">Настройте масштаб и положение. На сервер отправится только квадрат 512×512.</p><canvas id="avatarCropCanvas" width="512" height="512"></canvas><div class="crop-controls"><label class="crop-control"><span>Масштаб</span><input id="cropZoom" type="range" min="1" max="3" step="0.01" value="1"></label><label class="crop-control"><span>По горизонтали</span><input id="cropX" type="range" min="-100" max="100" step="1" value="0"></label><label class="crop-control"><span>По вертикали</span><input id="cropY" type="range" min="-100" max="100" step="1" value="0"></label></div><div class="confirm-actions" style="margin-top:18px"><button class="btn" id="cropCancel">Отмена</button><button class="btn primary" id="cropApply">Обрезать и загрузить</button></div></div></div>
<div class="screen theme-modal-screen" id="themeModal" role="dialog" aria-modal="true" aria-labelledby="themeModalTitle"><div class="theme-modal-card"><div class="theme-modal-head"><div><h2 id="themeModalTitle">Оформление XASS</h2><p class="row-sub">Выберите стиль интерфейса и акцентный цвет</p></div><button class="btn theme-modal-close" id="themeModalClose" type="button" aria-label="Закрыть">×</button></div><div class="theme-grid" id="themeModalGrid"></div><div class="setup-divider" style="margin:16px 0"></div><div class="theme-accent-section"><div class="label" style="margin-bottom:8px"><span>Акцентный цвет (независимый)</span><button class="btn-link" id="modalResetAccentBtn" type="button" aria-label="Сбросить акцентный цвет к значению темы по умолчанию">По умолчанию</button></div><div class="theme-accent-picker-row"><input class="color-input theme-color-input" id="modalThemeAccentPicker" type="color" value="#376dff" aria-label="Выбор акцентного цвета"><div class="theme-swatches" id="modalThemeSwatches"></div></div><div class="row-sub" style="margin-top:8px">Тонкая настройка акцента поверх выбранной темы.</div></div></div></div>
<div class="toast" id="toast"></div>
<main class="wrap" id="app" hidden>
 <header class="head"><div class="brand"><img src="/assets/xass-app-icon-192.png" alt=""><span>XASS</span></div><div class="head-actions"><button class="theme-quick-btn" id="themeQuickBtn" type="button" aria-label="Сменить тему" title="Оформление и темы"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="13.5" cy="6.5" r=".7" fill="currentColor"/><circle cx="17.5" cy="10.5" r=".7" fill="currentColor"/><circle cx="8.5" cy="7.5" r=".7" fill="currentColor"/><circle cx="6.5" cy="12.5" r=".7" fill="currentColor"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"/></svg><span>Тема</span><span class="theme-btn-dot" id="headThemeDot"></span></button><div class="head-state"><span class="dot" id="headDot"></span><span id="headStatus">Подключение</span><span class="head-version" id="headVersion">—</span></div></div></header>

 <section class="view on" id="view-home">
  <div class="intro"><div class="eyebrow">Обзор</div><h1 id="helloTitle">Мой XASS</h1><p>Ваши устройства</p></div>
  <div class="studio-deck">
   <button class="studio-tile studio-main" data-view="link">
    <span class="studio-art" aria-hidden="true"><i></i><i></i><span data-symbol="pair"></span></span>
    <span class="studio-kicker"><span data-symbol="lock"></span>XAIPS</span>
    <strong>Обмен</strong><span>Файлы, сообщения<br>и показ экрана</span>
    <span class="studio-connect">Связать устройства <span data-symbol="next"></span></span>
   </button>
   <button class="studio-tile studio-music" data-view="music">
    <span class="studio-disc" aria-hidden="true"></span>
    <span class="studio-glyph" data-symbol="music"></span>
    <strong>Музыка</strong><span id="studioTrack">Медиатека</span>
   </button>
   <button class="studio-tile studio-ai" data-view="models">
    <span class="studio-glyph" data-symbol="spark"></span>
    <strong>Модели ИИ</strong><span>Ollama и Hermes</span>
   </button>
  </div>
  <div class="studio-links">
   <button data-panel="archive"><span data-symbol="archive"></span>Архив</button>
   <button data-panel="files"><span data-symbol="folder"></span>Файлы ПК</button>
   <button data-panel="bot"><span data-symbol="bubble"></span>Бот</button>
   <button data-view="weather"><span data-symbol="weather"></span>Погода</button>
   <button data-view="site"><span data-symbol="user"></span>Профиль</button>
   <button data-panel="iphone"><span data-symbol="key"></span>Вход</button>
  </div>
  <button class="xi-entry" data-inbox="settings" hidden><span data-symbol="bubble"></span><span><b>Уведомления об удалениях</b><small>Карточки, звук и проверка доставки</small></span><i>›</i></button>
  <details class="xi-apps" id="xassApps">
   <summary><img src="/assets/xass-app-icon-192.png" alt=""><span><b>Скачать XASS</b><small>Windows, iOS, Android, macOS и Linux</small></span></summary>
   <div class="xi-downloads">
    <strong>0.22.0 · Бета 1</strong>
    <a target="_blank" rel="noopener noreferrer" href="https://github.com/lucifervalter-a11y/XASS/releases/download/native-test-0.22.0-beta.1/XASS-Native-Test-Setup.exe">Windows x64 <small>Установщик WinUI 3 · EXE</small></a>
    <a target="_blank" rel="noopener noreferrer" href="https://github.com/lucifervalter-a11y/XASS/releases/download/native-test-0.22.0-beta.1/XASS-0.22.0-unsigned.ipa">iPhone и iPad <small>IPA · нужна подпись приложения, виджета и WebRTC</small></a>
    <a target="_blank" rel="noopener noreferrer" href="https://github.com/lucifervalter-a11y/XASS/releases/download/native-test-0.22.0-beta.1/XASS-Android-0.22.0-preview.apk">Android <small>APK · отдельная тестовая подпись</small></a>
    <a target="_blank" rel="noopener noreferrer" href="https://github.com/lucifervalter-a11y/XASS/releases/download/native-test-0.22.0-beta.1/XASS-0.22.0-local-macOS.zip">macOS <small>ZIP · Intel и Apple Silicon, без нотарификации</small></a>
    <a target="_blank" rel="noopener noreferrer" href="https://github.com/lucifervalter-a11y/XASS/releases/download/native-test-0.22.0-beta.1/xass-studio_0.22.0_all.deb">Linux <small>DEB · Debian и Ubuntu</small></a>
    <p>На iPhone без IPA: откройте веб-версию в Safari → «Поделиться» → «На экран Домой».</p>
    <a target="_blank" rel="noopener noreferrer" href="https://github.com/lucifervalter-a11y/XASS/releases/tag/native-test-0.22.0-beta.1">Инструкция и контрольные суммы ↗</a>
   </div>
  </details>
  <div class="quick-actions" role="toolbar" aria-label="Быстрые действия">
   <button class="quick-chip hermes-quick-chip" id="quickHermes" type="button" data-view="hermes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2a4 4 0 0 1 4 4v1a4 4 0 0 1 4 4v2a4 4 0 0 1-4 4h-1v3a2 2 0 0 1-2 2h-2a2 2 0 0 1-2-2v-3H8a4 4 0 0 1 4-4V6a4 4 0 0 1 4-4Z"/><path d="M9 10h.01M15 10h.01M9 14h6"/></svg>XASS AI</button>
   <button class="quick-chip" id="quickLockAll" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>Лок всех ПК</button>
   <button class="quick-chip" id="quickAway" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg><span id="quickAwayLabel">Не в сети</span></button>
   <button class="quick-chip" id="quickCheckPC" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>Проверить ПК</button>
   <button class="quick-chip" id="quickOpenMusic" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></svg>Плеер</button>
   <button class="quick-chip" id="quickThemeBtn" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="13.5" cy="6.5" r=".7" fill="currentColor"/><circle cx="17.5" cy="10.5" r=".7" fill="currentColor"/><circle cx="8.5" cy="7.5" r=".7" fill="currentColor"/><circle cx="6.5" cy="12.5" r=".7" fill="currentColor"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"/></svg>Тема</button>
  </div>
  <div class="section"><div class="section-head"><h2 class="section-title">Состояние</h2><span class="section-note" id="appVersion">—</span></div><div class="metrics" id="homeMetrics"></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Устройства</h2><button class="btn" data-view="tools">Управление</button></div>
   <div class="row-sub" id="homeDevicesStatus" role="status"></div>
   <button class="btn" type="button" id="homeDevicesRetry" hidden>Повторить загрузку</button>
   <div class="line-list" id="homeDevices" aria-busy="false" hidden></div>
  </div>
  <div class="section"><a class="home-site" id="homeOpenSite" href="/profile.php" target="_blank" rel="noopener"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18"/></svg><div><div class="row-title">Открыть публичный сайт</div><div class="row-sub">Проверить, как профиль выглядит для посетителей.</div></div><svg class="home-site-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M7 17 17 7M8 7h9v9"/></svg></a></div>
  <div class="section"><div class="pwa-card"><div class="eyebrow">XASS на iPhone</div><div class="row-title" style="font-size:19px;margin-top:8px">Ссылка для домашнего экрана</div><p class="row-sub">Откройте её в Safari, войдите через Telegram и выберите «Поделиться» → «На экран Домой».</p><input class="pwa-url" id="pwaUrl" readonly aria-label="Ссылка XASS для iPhone"><div class="toolbar"><button class="btn primary" id="copyPwaLinkBtn">Копировать ссылку</button><button class="btn" id="sharePwaBtn">Отправить</button></div></div></div>
  <div class="section"><div class="feature feature-grid"><div><div class="eyebrow">Сейчас играет · <span id="homeSource">—</span></div><div class="weather-value" id="homeTrack">Нет свежих данных</div><div class="weather-detail" id="homeTrackHint">Музыкальный поиск доступен в отдельном разделе.</div></div><img class="feature-mark" src="/assets/xass-app-icon-192.png" alt=""></div></div>
 </section>

 <section class="view studio-view" id="view-link" aria-labelledby="linkTitle">
  <div class="studio-heading"><div><p>XAIPS · 01</p><h1 id="linkTitle">Обмен</h1></div>
   <button id="linkLeave" class="studio-button destructive" hidden>Завершить</button></div>
  <p id="linkNotice" role="status" hidden></p>
  <div id="linkSaved" class="studio-panel" hidden>
   <h2>Знакомое устройство</h2>
   <p>Откройте «Обмен» на обоих устройствах и нажмите «Подключиться без кода». Экран и файлы не передаются автоматически.</p>
   <button id="linkAgain" class="studio-button primary">Подключиться без кода</button>
   <button id="linkForget" class="studio-button soft">Забыть устройство</button>
  </div>
  <div class="studio-pair" id="linkStart">
   <div class="studio-panel studio-orbit">
    <div class="studio-art" aria-hidden="true"><i></i><i></i><span data-symbol="pair"></span></div>
    <h2>Первое устройство</h2>
    <p>Начните здесь, а на другом устройстве откройте «Обмен» в том же аккаунте XASS.</p>
    <button class="studio-button primary" id="linkCreate">Создать код</button>
   </div>
   <form class="studio-panel" id="linkJoin">
    <span class="studio-glyph" data-symbol="key"></span>
    <h2>У меня есть код</h2>
    <p>Введите 10 символов с экрана первого устройства.</p>
    <input id="linkCode" class="studio-input" aria-label="Код подключения" placeholder="XXXXX XXXXX" maxlength="13" autocapitalize="characters" autocomplete="off" spellcheck="false" required>
    <button class="studio-button soft" id="linkConnect">Подключиться</button>
   </form>
  </div>
  <div class="studio-panel studio-centered" id="linkWait" hidden>
   <span class="studio-glyph" data-symbol="pair"></span><h2 id="linkWaitTitle">Код подключения</h2>
   <output id="linkNumber"></output>
   <p id="linkInstructions"></p>
   <button id="linkAccept" class="studio-button primary" hidden>Цифры совпадают</button>
   <button id="linkReject" class="studio-button destructive" hidden>Не совпадают</button>
  </div>
  <div id="linkLive" hidden>
   <div class="studio-panel studio-bar">
    <span class="studio-glyph" data-symbol="lock"></span><div><h2>Устройства связаны</h2><p>Сквозное шифрование · XAIPS/1</p></div>
    <input type="file" id="linkPicker" hidden>
    <button class="studio-button soft" id="linkChoose">Файл</button>
    <button class="studio-button soft" id="linkPresent">Показать экран</button>
    <button class="studio-button soft" id="linkRequestScreen" hidden>Запросить показ</button>
   </div>
   <p class="studio-caption" id="linkCaptureInfo"></p>
   <button id="linkRemember" class="studio-button soft">Запомнить устройство</button>
   <div class="studio-panel" id="linkTransfer" hidden aria-live="polite">
    <h3 id="linkFileName"></h3><p id="linkFileNote"></p>
    <progress id="linkProgress" max="1" value="0" hidden></progress>
    <div class="studio-row">
     <button id="linkReceive" class="studio-button primary" hidden>Принять</button>
     <button id="linkDecline" class="studio-button soft" hidden>Отказаться</button>
     <a id="linkSave" class="studio-button primary" hidden>Сохранить</a>
     <button id="linkCancelFile" class="studio-button soft" hidden>Отменить</button>
    </div>
   </div>
   <div class="studio-panel" id="linkScreen" hidden>
    <div class="studio-row"><h3 id="linkStreamStatus"></h3>
     <button class="studio-button primary" id="linkWatch" hidden>Смотреть</button>
     <button class="studio-button destructive" id="linkStop">Остановить</button></div>
    <video id="linkVideo" autoplay muted playsinline hidden></video>
   </div>
   <div class="studio-panel studio-chat">
    <div class="studio-log" role="log" id="linkLog" aria-label="Сообщения в сеансе"></div>
    <form class="studio-compose" id="linkWrite">
     <input class="studio-input" id="linkText" maxlength="4000" autocomplete="off" placeholder="Сообщение" aria-label="Сообщение" required>
     <button class="studio-button primary" aria-label="Отправить" data-symbol="up"></button>
    </form>
   </div>
  </div>
  <p class="studio-disclosure"><span data-symbol="lock"></span>Только для ваших устройств. Сообщения и файлы исчезнут при завершении сеанса. Сохраните нужное заранее. Обычные чаты Telegram не меняются.</p>
 </section>
 <section class="view studio-view" id="view-models" aria-labelledby="modelTitle">
  <div class="studio-heading"><div><p>Рабочее пространство</p><h1 id="modelTitle">Модели ИИ</h1></div>
   <button id="modelReload" class="studio-button soft" data-symbol="refresh" aria-label="Обновить модели"></button></div>
  <div class="studio-pair" id="modelSources">
   <button class="studio-panel studio-provider" id="model-ollama" aria-pressed="false">
    <span class="studio-glyph" data-symbol="local"></span>
    <span class="studio-provider-name">Ollama</span><span class="studio-caption">Локальные модели</span>
    <span class="studio-state" id="modelState-ollama">Проверяем доступ…</span></button>
   <button class="studio-panel studio-provider" id="model-hermes" aria-pressed="false">
    <span class="studio-glyph" data-symbol="spark"></span>
    <span class="studio-provider-name">Hermes</span><span class="studio-caption">Внешние провайдеры</span>
    <span class="studio-state" id="modelState-hermes">Проверяем доступ…</span></button>
  </div>
  <p id="modelNotice" role="status" hidden></p>
  <div id="modelChat" class="studio-panel studio-chat" hidden>
   <div class="studio-row">
    <select class="studio-input" aria-label="Модель" id="modelList"></select>
    <button id="modelClear" class="studio-button soft">Новый диалог</button>
   </div>
   <p class="studio-caption" id="modelPrivacy"></p>
   <div class="studio-log" role="log" id="modelLog" aria-label="Диалог с моделью"></div>
   <form id="modelWrite" class="studio-compose">
    <textarea id="modelText" class="studio-input" placeholder="Напишите сообщение" aria-label="Сообщение для модели" rows="2" maxlength="4000" required></textarea>
    <button class="studio-button primary" id="modelSend" aria-label="Отправить" data-symbol="up"></button>
   </form>
  </div>
  <div class="studio-panel studio-instructions" id="modelHelp">
   <h2>Подключение</h2>
   <p id="modelGuide">Выберите источник, чтобы увидеть настройки.</p>
   <button class="studio-button soft" data-view="hermes">Панель Hermes</button>
  </div>
 </section>
  <section class="view" id="view-hermes">
  <div class="intro hermes-intro">
   <div class="eyebrow"><span class="hermes-badge-glow">XASS AI · LOCAL AGENT</span></div>
   <div class="hermes-hero-title">
    <h1>XASS AI</h1>
    <div class="hermes-status-badge offline" id="hermesStatusPill" title="Статус XASS AI">
     <span class="hermes-status-dot"></span>
     <span id="hermesStatusText">Проверка…</span>
    </div>
   </div>
   <p>Локальный runtime XASS AI проверяется отдельно. Диалоги и выполнение действий недоступны, пока не подключён подтверждённый WebSocket-транспорт.</p>
  </div>

  <div class="section hermes-toolbar-section">
   <div class="hermes-controls-bar">
    <div class="hermes-control-group">
     <label class="label" for="hermesModelSelect">Модель</label>
     <div class="hermes-select-wrap">
      <select class="input hermes-select" id="hermesModelSelect" aria-label="Среда выполнения XASS AI" disabled>
       <option value="xass-ai-local">XASS AI · local runtime</option>
      </select>
     </div>
    </div>

    <div class="hermes-control-group">
     <label class="label" for="hermesSessionSelect">Сессия</label>
     <div class="hermes-session-selector">
      <select class="input hermes-select" id="hermesSessionSelect" aria-label="Выбор подтверждённой сессии XASS AI" disabled>
       <option value="">Нет активных сессий</option>
      </select>
      <button class="btn blue hermes-new-session-btn" id="hermesNewSessionBtn" type="button" title="Новая сессия" aria-label="Создать новую сессию">
       <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg>
       <span>Новая</span>
      </button>
     </div>
    </div>

    <div class="hermes-token-stat">
     <span class="label">Контекст</span>
     <div class="hermes-token-pill" id="hermesTokenPill" title="Использовано токенов в текущей сессии">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/></svg>
      <span id="hermesTokenText">—</span>
     </div>
    </div>
   </div>
  </div>

  <div class="section hermes-chat-section">
   <div class="hermes-chat-wrapper">
    <div class="hermes-chat-history" id="hermesChatHistory" role="log" aria-live="polite">
     <!-- Filled dynamically by miniapp-hermes.js -->
    </div>

    <div class="hermes-typing-indicator" id="hermesTypingIndicator" style="display: none;">
     <div class="hermes-typing-inner">
      <div class="hermes-status-dot pulse"></div>
      <span class="hermes-typing-text">XASS AI выполняет запрос…</span>
      <div class="hermes-dots">
       <span></span><span></span><span></span>
      </div>
     </div>
    </div>

    <div class="hermes-prompt-area">
     <div class="hermes-quick-chips" role="toolbar" aria-label="Быстрые запросы XASS AI">
      <button type="button" class="hermes-action-chip" data-hermes-prompt="Проверить состояние сервера XASS, нагрузку CPU, RAM и активные службы">
       <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="2" width="20" height="8" rx="2"/><rect x="2" y="14" width="20" height="8" rx="2"/><line x1="6" y1="6" x2="6.01" y2="6"/><line x1="6" y1="18" x2="6.01" y2="18"/></svg>
       Проверить сервер
      </button>
      <button type="button" class="hermes-action-chip" data-hermes-prompt="Проведи глубокий анализ последних логов и журнала событий на ошибки и аномалии">
       <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>
       Анализ логов
      </button>
      <button type="button" class="hermes-action-chip" data-hermes-prompt="Напиши production-ready скрипт автоматического бэкапа и мониторинга для XASS">
       <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>
       Написать скрипт
      </button>
      <button type="button" class="hermes-action-chip" data-hermes-prompt="Выполни комплексный аудит безопасности: Passkey, открытые порты, конфигурация и SSH">
       <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
       Аудит безопасности
      </button>
      <button type="button" class="hermes-action-chip" data-hermes-prompt="Проверь доступность всех подключённых Windows ПК-агентов и статус локальных архивов">
       <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/></svg>
       Статус ПК
      </button>
     </div>

     <form class="hermes-input-box" id="hermesChatForm" onsubmit="return false;">
      <textarea class="input hermes-textarea" id="hermesPromptInput" rows="1" maxlength="8000" placeholder="Запрос для XASS AI (Enter — отправить, Shift+Enter — новая строка)" aria-label="Запрос для XASS AI" disabled></textarea>
      <div class="hermes-input-actions">
       <button class="btn hermes-clear-chat-btn" id="hermesClearSessionBtn" type="button" title="Очистить сообщения текущей сессии" aria-label="Очистить сообщения текущей сессии">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
       </button>
       <button class="btn primary hermes-send-btn" id="hermesSendBtn" type="submit" aria-label="Отправить запрос XASS AI" disabled>
        <svg class="send-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>
        <div class="send-spin" style="display:none"></div>
       </button>
      </div>
     </form>
    </div>
   </div>
  </div>
 </section>

<section class="view" id="view-music">
  <div id="xassMusic"></div>
  <details class="setup-details xm-legacy"><summary>Источники, поиск и подключения</summary><div class="detail-body">
  <div class="section"><div class="section-head"><h2 class="section-title">Источник «Сейчас играет»</h2><span class="section-note" id="musicFreshness">LIVE</span></div><div class="seg" id="sourceSeg"><button data-source="pc_agent">ПК</button><button data-source="iphone">iPhone</button><button data-source="vk">VK</button></div><div class="feature"><div class="eyebrow" id="musicSourceLabel">Источник</div><div class="weather-value" id="musicNow">Нет свежих данных</div><div class="weather-detail" id="musicEmptyHint">Источник пока не прислал трек. Поиск ниже всё равно работает.</div></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Найти музыку</h2><span class="section-note">5 сервисов</span></div><div class="search"><input class="input" id="musicInput" placeholder="Исполнитель — трек"><button class="btn primary" id="musicBtn">Найти</button></div><div class="music-result" id="musicResult"><div class="track"><img class="track-art" id="musicArt" alt=""><div><div class="track-title" id="musicTitle"></div><div class="track-meta" id="musicMeta"></div></div></div><div class="links" id="musicLinks"></div></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Подключения</h2></div><div class="line-list"><div class="row"><div class="row-main"><div class="row-title">Discord username</div><div class="row-sub">Нужен для статуса активности на сайте.</div></div></div></div><div class="search"><input class="input" id="discordTag" placeholder="username"><button class="btn" id="discordSave">Сохранить</button></div><div class="field"><label class="label"><span>VK App ID</span><span id="vkState">не подключён</span></label><div class="search"><input class="input" id="vkAppId" inputmode="numeric" placeholder="12345678"><button class="btn" id="vkSave">Сохранить</button></div></div><button class="btn blue" id="vkConnect" style="width:100%;margin-top:9px">Подключить ВКонтакте</button></div>
  </div></details>
 </section>

 <section class="view" id="view-tools">
  <div class="intro"><div class="eyebrow">Инструменты</div><h1>Управление без потерь.</h1><p>Настройки бота, Windows-агенты, блокировка экрана и обслуживание сервера.</p></div>
  <div class="section" id="themeSection">
   <div class="section-head"><h2 class="section-title">Оформление</h2><span class="section-note" id="currentThemeNote">CYBER</span></div>
   <div class="setup-card theme-showcase-card">
    <div class="setup-title">Темы и визуальный стиль</div>
    <p class="setup-note">Переключайте интерфейс на лету. Все карточки, плеер, консоль и меню мгновенно адаптируются под выбранную цветовую гамму.</p>
    <div class="theme-grid" id="toolsThemeGrid"></div>
    <div class="setup-divider" style="margin:16px 0"></div>
    <div class="theme-accent-section">
     <div class="label" style="margin-bottom:8px"><span>Акцентный цвет (независимый)</span><button class="btn-link" id="toolsResetAccentBtn" type="button">Сбросить к теме</button></div>
     <div class="theme-accent-picker-row">
      <input class="color-input theme-color-input" id="toolsThemeAccentPicker" type="color" value="#376dff" aria-label="Выбор акцентного цвета">
      <div class="theme-swatches" id="toolsThemeSwatches"></div>
     </div>
     <div class="row-sub" style="margin-top:8px">Меняет основной цвет кнопок, графиков, подсветки и плеера поверх любой темы.</div>
    </div>
   </div>
  </div>
  <div class="section"><div class="section-head"><h2 class="section-title">Бот</h2><span class="section-note">OWNER</span></div><button type="button" class="xi-entry" data-inbox="settings" hidden><span><b>Удаления и правки</b><small>Проверить доставку и настроить звук</small></span><i>›</i></button><div class="line-list"><div class="row"><div class="row-main"><div class="row-title">Сохранение сообщений</div><div class="row-sub" id="saveModeDesc">—</div></div><button class="btn" id="saveModeBtn">Сменить</button></div><div class="row"><div class="row-main"><div class="row-title">Тихие часы</div><div class="row-sub" id="quietDesc">—</div></div><button class="toggle" id="quietToggle" aria-label="Тихие часы"></button></div><div class="row"><div class="row-main"><div class="row-title">Режим «Не в сети»</div><div class="row-sub" id="awayDesc">—</div></div><button class="toggle" id="awayToggle" aria-label="Режим не в сети"></button></div></div><div class="field"><label class="label"><span>Текст автоответа</span><span id="awayCount">0</span></label><textarea class="input" id="awayMessage" maxlength="4000" placeholder="Напишите полный автоответ…"></textarea><button class="btn blue" id="awaySaveBtn" style="width:100%;margin-top:9px">Сохранить автоответ</button></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Сценарии</h2><span class="section-note">AUTOMATION</span></div><div class="line-list" id="scenarioList"></div><details class="setup-details" style="margin-top:12px"><summary>Новый пользовательский сценарий</summary><div class="detail-body"><input class="input" id="scenarioName" maxlength="120" placeholder="Название сценария"><div class="form-grid" style="margin-top:10px"><input class="input" id="scenarioIcon" maxlength="32" value="bolt" placeholder="Иконка: bolt"><input class="color-input" id="scenarioColor" type="color" value="#376dff"><label class="field"><span class="label">Задержка между шагами, сек.</span><input class="input" id="scenarioDelay" type="number" min="0" max="3600" value="0"></label><label class="field"><span class="label">Ежедневное расписание</span><input class="input" id="scenarioSchedule" type="time"></label></div><div class="field"><div class="label"><span>Устройства</span><span>пусто = все</span></div><div class="channel-list" id="scenarioDevices"></div></div><div class="line-list" style="margin-top:10px"><label class="row"><input type="checkbox" id="scenarioAway"><span class="row-main"><span class="row-title">Включить «Не в сети»</span></span></label><label class="row"><input type="checkbox" id="scenarioReturn"><span class="row-main"><span class="row-title">Выключить «Не в сети»</span></span></label><label class="row"><input type="checkbox" id="scenarioQuiet"><span class="row-main"><span class="row-title">Включить тихие часы</span></span></label><label class="row"><input type="checkbox" id="scenarioQuietOff"><span class="row-main"><span class="row-title">Выключить тихие часы</span></span></label><label class="row"><input type="checkbox" id="scenarioCheck"><span class="row-main"><span class="row-title">Проверить все ПК</span></span></label><label class="row"><input type="checkbox" id="scenarioLock"><span class="row-main"><span class="row-title">Заблокировать все ПК</span></span></label><label class="row"><input type="checkbox" id="scenarioUpdate"><span class="row-main"><span class="row-title">Обновить все ПК</span></span></label></div><label class="row"><input type="checkbox" id="scenarioEnabled" checked><span class="row-main"><span class="row-title">Сценарий включён</span></span></label><button class="btn blue" id="scenarioSaveBtn" style="width:100%;margin-top:10px">Сохранить сценарий</button></div></details></div>
  <div class="section"><div class="section-head"><h2 class="section-title">iPhone и веб‑приложение</h2><span class="section-note">ONE TAP</span></div><div class="setup-card"><div class="setup-title">Вход одной ссылкой</div><p class="setup-note">Укажите публичный HTTPS‑адрес XASS. Ссылка действует 10 минут и только один раз: откройте её в Safari, затем добавьте XASS на экран «Домой».</p><div class="field"><label class="label" for="pwaPublicUrl"><span>Публичный адрес сервера</span><span>HTTPS</span></label><input class="input mono" id="pwaPublicUrl" inputmode="url" autocomplete="url" placeholder="https://xass.example"></div><button class="btn primary" id="createIosLinkBtn" style="width:100%;margin-top:10px">Создать ссылку для iPhone</button><div class="pair-link-panel" id="iosPairPanel"><label class="label" for="iosPairLink"><span>Одноразовая ссылка</span><span>Не пересылайте</span></label><input class="pwa-url mono" id="iosPairLink" readonly aria-label="Одноразовая ссылка XASS"><div class="pair-expiry" id="iosPairExpiry"></div><div class="toolbar" style="margin-top:12px"><button class="btn" id="copyIosPairLinkBtn">Копировать</button><button class="btn blue" id="shareIosPairLinkBtn">Открыть / отправить</button></div></div><div class="setup-divider"></div><div class="security-card"><div class="security-icon">◉</div><div class="setup-title">Face ID / Passkey</div><p class="setup-note">После первого входа через Telegram добавьте биометрический ключ. На iPhone используется Face ID или Touch ID, на Windows — Windows Hello.</p><button class="btn primary" id="registerPasskeyBtn" style="width:100%;margin-top:12px">Добавить Face ID / Passkey</button><div class="security-list" id="passkeyList"></div></div><div class="setup-divider"></div><details class="setup-details"><summary>Настройка кнопки Telegram и BotFather</summary><div class="detail-body"><p class="setup-note" id="domainNotice">Это дополнительная настройка кнопки внутри Telegram. На вход iPhone по одноразовой ссылке она не влияет.</p><input class="pwa-url" id="botFatherDomain" readonly aria-label="Домен для BotFather"><div class="readiness" id="domainReadiness"><div class="ready-row" data-ready="bot_username"><span class="ready-icon">·</span><span>Бот определён</span></div><div class="ready-row" data-ready="owner_user_id"><span class="ready-icon">·</span><span>OWNER_USER_ID настроен</span></div><div class="ready-row" data-ready="https"><span class="ready-icon">·</span><span>HTTPS доступен</span></div></div><div class="toolbar"><button class="btn" id="copyDomainBtn">Копировать домен</button><button class="btn blue" id="openBotFatherBtn">Открыть BotFather</button></div><ol class="steps"><li>В @BotFather отправьте <b>/setdomain</b> и выберите бота XASS.</li><li>Отправьте только домен из поля выше — без https:// и пути.</li><li>Кнопка Mini App обновляется автоматически после создания ссылки.</li></ol></div></details></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Windows</h2><span class="section-note">AGENT</span></div><div class="install-row"><img src="/assets/xass-app-icon-192.png" alt=""><div><div class="row-title">XASS для Windows</div><div class="row-sub" id="installerMeta">Проверяю установщик…</div></div></div><div class="toolbar" style="margin-top:14px"><button class="btn primary" id="downloadInstallerBtn">Скачать установщик</button><button class="btn" id="pairBtn">Добавить ПК</button></div><div class="feature" id="pairPanel" style="display:none;margin-top:14px"><div class="eyebrow">Одноразовое подключение</div><div class="pair-visual"><img class="pair-qr" id="pairQr" alt="QR-код подключения XASS"><div><div class="pair-code" id="pairCode">—</div><input class="input mono" id="pairServerUrl" aria-label="Адрес сервера XASS" readonly placeholder="https://server.example"><div class="row-sub" id="pairExpiry"></div></div></div><div class="toolbar" style="margin-top:12px"><button class="btn" id="downloadPairBtn">Файл .xass</button><button class="btn" id="copyPcCodeBtn">Только код</button><button class="btn primary" id="copyPairBtn">Скопировать JSON</button></div></div><details class="studio-panel studio-server" id="monitorPanel">
    <summary>Добавить сервер Linux</summary>
    <p>Только мониторинг. XASS получает доступность, загрузку CPU, памяти, диска и время работы. Команд и доступа к файлам нет.</p>
    <ol>
     <li>Скачайте <button type="button" class="btn" id="monitorScript">xass_monitor.py</button> и перенесите в домашний каталог сервера. Нужен Python 3.9 или новее.</li>
     <li>В терминале сервера под обычным пользователем запустите:
     <code id="monitorCommand">python3 -I xass_monitor.py pair --name MyServer</code></li>
     <li>Создайте код здесь и введите в скрытом приглашении на сервере. Новый код заменит предыдущий неиспользованный код привязки.</li>
    </ol>
    <button class="btn primary" id="monitorPair">Код для сервера</button>
    <output id="monitorCode" hidden></output>
    <button class="btn" id="monitorUnit">Файл службы systemd</button>
    <p>Отправить один статус: <code>python3 -I xass_monitor.py once</code>Для непрерывной работы: <code>python3 -I xass_monitor.py run</code>Только доступность — добавьте <b>--ping-only</b>. Для остановки нажмите Ctrl+C. Подробности и автозапуск: <button class="btn" id="monitorHelp">Инструкция</button></p>
   </details>
   <details class="studio-panel studio-server" id="historicalPanel" hidden>
    <summary>Прежние устройства <span id="historicalCount"></span></summary>
    <p>История из резервной копии. У этих записей нет действующего ключа. Для подключения выпустите новый код.</p>
    <div id="historicalList"></div>
   </details>
   <div class="toolbar device-filters" id="deviceFilters"><button class="btn on" data-agent-filter="all">Все</button><button class="btn" data-agent-filter="online">В сети</button><button class="btn" data-agent-filter="offline">Offline</button><button class="btn" data-agent-filter="attention">Требуют внимания</button><button class="btn" data-agent-filter="update">Обновления</button></div><div class="line-list" id="deviceList" style="margin-top:12px"></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Сервер</h2><button class="btn" id="refreshBtn">Обновить данные</button></div><section id="nasDesk" aria-label="Состояние XASS" hidden></section><div class="metrics" id="serverMetrics"></div><div class="line-list system-status" id="systemStatusList"></div><div class="line-list" id="serviceList" style="margin-top:18px"></div><div id="serverOperations" class="toolbar" style="margin-top:14px"><button class="btn" id="checkUpdateBtn">Проверить обновление</button><button class="btn primary" id="runUpdateBtn">Обновить сервер</button><button class="btn danger" id="restartServerBtn">Перезапустить</button></div><pre class="row-sub mono" id="updateResult" style="display:none;white-space:pre-wrap;margin-top:12px"></pre></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Уведомления <span class="section-note" id="notificationCount"></span></h2><button class="btn" id="notificationsReadAll">Прочитать все</button></div><button type="button" class="xi-entry" data-inbox="settings" hidden><span><b>Удаления и правки</b><small>Проверить доставку и настроить звук</small></span><i>›</i></button><div class="seg" id="notificationFilters"><button class="on" data-notification-filter="">Все</button><button data-notification-filter="new">Новые</button><button data-notification-filter="action">Требуют действия</button></div><div class="line-list" id="notificationList"><div class="empty">Загрузка уведомлений…</div></div><button class="btn blue" id="pushEnableBtn" style="display:none;width:100%;margin-top:14px">Включить push в PWA</button><details class="setup-details" style="margin-top:14px"><summary>Каналы и приоритеты</summary><div class="detail-body" id="notificationPreferences"></div></details></div>
  <div class="section" id="archiveRoom">
   <header class="xa-top">
    <div><h2 class="section-title">Архив переписки</h2><p id="archiveSummary" role="status"></p><button class="xi-shortcut" data-inbox="settings" type="button" hidden>Уведомления об удалениях ›</button></div>
    <button id="conversationsRefresh" class="xa-circle" aria-label="Обновить архив" data-symbol="refresh"></button>
   </header>
   <div id="archiveNotice" role="status" hidden></div>
   <div class="xa-columns">
    <aside class="xa-sidebar" aria-label="Диалоги">
     <div class="xa-search"><input type="search" id="conversationSearch" placeholder="Поиск по диалогам" aria-label="Найти диалог" autocomplete="off"></div>
     <div id="archiveFilters" class="xa-pills" role="group" aria-label="Что показать">
      <button id="allChatsBtn" data-filter="all" aria-pressed="true">Все</button>
      <button id="deletedOnlyBtn" data-filter="delete" aria-pressed="false">Удалённые</button>
      <button id="editedOnlyBtn" data-filter="edit" aria-pressed="false">Правки</button>
      <button id="mediaOnlyBtn" data-filter="media" aria-pressed="false">Медиа</button>
     </div>
     <button id="archiveFeed" type="button" class="xa-feed" hidden></button>
     <div id="conversationList" aria-busy="false"></div>
    </aside>
    <div id="xaPlaceholder"><span data-symbol="bubble"></span><strong>Выберите диалог</strong><p>Здесь появится переписка, доступная вашему архиву.</p></div>
    <article id="conversationThread" hidden>
     <header class="xa-person">
      <button id="threadBack" aria-label="К диалогам" class="xa-circle"><span data-symbol="next"></span></button>
      <div id="threadFace" class="xa-face"></div><div class="xa-name"><h3 id="threadTitle"></h3><span id="threadStatus"></span></div>
      <button id="threadFind" class="xa-circle" aria-label="Поиск по сообщениям" data-symbol="search"></button>
      <button id="threadAI" class="xa-circle" aria-label="Разобрать переписку с ИИ" data-symbol="spark"></button>
     </header>
     <div class="xa-thread-tools" hidden id="threadTools">
      <input type="search" id="threadQuery" placeholder="Искать среди загруженных" aria-label="Поиск по тексту и правкам" autocomplete="off">
      <span id="threadHits" aria-live="polite"></span>
     </div>
     <div class="xa-stream" id="archiveStream" tabindex="0" aria-label="Сообщения">
      <button id="threadMore" hidden>Показать более ранние</button>
      <div id="threadMessages"></div>
     </div>
     <button id="threadBottom" class="xa-circle" aria-label="В конец переписки" hidden data-symbol="next"></button>
     <footer id="threadHint">Только просмотр · сообщения в Telegram не изменяются</footer>
    </article>
   </div>
   <details class="xa-info"><summary>Что попадает в архив?</summary>
    Только доступные сообщения из подключённых диалогов Telegram Business.
    Если пришёл лишь номер удаления, текста может не быть. Одноразовые и защищённые файлы не копируются.
    Диагностика бота: /diagnostics.
   </details>
   <dialog id="xaAssist" aria-labelledby="xaAssistTitle">
    <header><h3 id="xaAssistTitle">Разобрать переписку</h3><button class="xa-circle" id="xaDismiss" aria-label="Закрыть помощника">×</button></header>
    <p id="xaScope"></p>
    <select id="xaTask" aria-label="Поручение">
     <option value="summary">Краткая сводка</option>
     <option value="reply">Подготовить ответ</option>
     <option value="tasks">Выделить договорённости</option>
     <option value="custom">Свой вопрос</option>
    </select>
    <textarea id="xaInstruction" maxlength="700" rows="2" placeholder="Например: что нужно сделать сегодня?" aria-label="Уточнение к задаче"></textarea>
    <label for="xaInput">Текст для анализа · можно изменить</label>
    <textarea id="xaInput" rows="6" maxlength="11500" aria-label="Текст для анализа"></textarea>
    <select id="xaProvider" aria-label="Где выполнить задачу"><option value="">Не выбрано</option></select>
    <p id="xaPrivacy"></p>
    <button class="studio-button primary" id="xaRun" disabled>Выполнить</button>
    <p id="xaResult" role="status"></p>
    <button id="xaCopy" class="studio-button soft" hidden>Скопировать результат</button>
   </dialog>
  </div>
  <div class="section"><div class="section-head"><h2 class="section-title">Данные и диагностика</h2></div><div class="disclosure"><details><summary>Последние события</summary><div class="detail-body"><button class="btn" id="logsBtn">Обновить 30</button><div id="logList"></div></div></details><details><summary>Журнал опасных действий</summary><div class="detail-body"><div id="actionAuditList"></div></div></details><details><summary>Резервная копия настроек</summary><div class="detail-body"><p class="muted">Профиль, проекты, цитаты и безопасные настройки — без токенов, паролей и ключей агента.</p><div class="toolbar" style="margin-top:10px"><button class="btn blue" id="configExportBtn">Скачать копию</button><button class="btn" id="configImportBtn">Восстановить</button></div><input type="file" id="configImportFile" accept="application/json,.json" hidden></div></details><details><summary>Диагностика</summary><div class="detail-body"><p class="muted">Копия безопасной сводки без токенов и ключей.</p><button class="btn" id="copyDiag" style="margin-top:10px">Копировать диагностику</button></div></details></div></div>
 </section>

 <section class="view" id="view-weather">
  <div class="intro"><div class="eyebrow">Погода</div><h1>Живая сводка.</h1><p>Город, температура и условия обновляются автоматически в одном спокойном блоке.</p></div><div class="section"><div class="feature"><div class="eyebrow" id="weatherPlace">Погода</div><div class="weather-value" id="weatherMain">Обновляется…</div><div class="weather-detail" id="weatherDetails"></div></div></div>
 </section>

 <section class="view" id="view-site">
  <div class="intro"><div class="eyebrow">Сайт</div><h1>Профиль без лишнего.</h1><p>Контент, цитаты и проекты собраны в понятный мобильный редактор.</p></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Предпросмотр</h2><button class="btn" id="openSiteBtn">Открыть сайт</button></div><div class="profile-preview"><img id="siteAvatarPreview" src="/assets/xass-app-icon-192.png" alt="Предпросмотр аватара"><div><div class="preview-name" id="sitePreviewName">XASS</div><div class="preview-title" id="sitePreviewTitle">Публичный профиль</div></div><div class="save-state" id="profileSaveState">Сохранено</div></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Редактор</h2><span class="section-note">OWNER</span></div><div class="editor-block"><h3 class="editor-title">Основное</h3><div class="form-grid"><div class="field"><label class="label" for="siteName">Имя</label><input class="input" id="siteName" autocomplete="name"></div><div class="field"><label class="label" for="siteUsername">Username</label><input class="input" id="siteUsername" autocomplete="username"></div><div class="field full"><label class="label" for="siteTitle">Заголовок</label><input class="input" id="siteTitle"></div><div class="field full"><label class="label" for="siteBio">О себе</label><textarea class="input" id="siteBio" maxlength="2000"></textarea></div><div class="field full"><label class="label" for="siteTelegram">Telegram URL</label><input class="input" id="siteTelegram" inputmode="url"></div></div><input type="hidden" id="siteQuote"></div>
   <div class="editor-block"><h3 class="editor-title">Аватар</h3><div class="avatar-editor"><img class="avatar-preview" id="siteAvatarEditPreview" src="/assets/xass-app-icon-192.png" alt="Аватар"><div><input class="input" id="siteAvatar" placeholder="URL или загруженный файл"><input type="file" id="siteAvatarFile" accept="image/jpeg,image/png,image/webp" hidden><div class="toolbar" style="margin-top:9px"><button class="btn blue" id="chooseAvatarBtn" type="button">Выбрать из галереи</button><button class="btn" id="clearAvatarBtn" type="button">Убрать</button></div><div class="avatar-helper">JPG, PNG или WebP до 8 МБ. Рекомендуемый размер — квадрат от 512 px.</div></div></div></div>
   <div class="editor-block"><h3 class="editor-title">Стиль и виджеты</h3><div class="site-style-grid"><div><label class="label" for="siteAccent">Акцент</label><input class="color-input" id="siteAccent" type="color" value="#376dff"></div><div><div class="label">Показывать на сайте</div><div class="widget-grid"><label class="widget-option"><input type="checkbox" data-site-widget="about">Обо мне</label><label class="widget-option"><input type="checkbox" data-site-widget="quotes">Цитаты</label><label class="widget-option"><input type="checkbox" data-site-widget="music">Музыка</label><label class="widget-option"><input type="checkbox" data-site-widget="weather">Погода</label><label class="widget-option"><input type="checkbox" data-site-widget="projects">Проекты</label><label class="widget-option"><input type="checkbox" data-site-widget="contacts">Контакты</label></div></div></div></div>
   <div class="editor-block"><h3 class="editor-title">Ссылки и технологии</h3><details class="editor-detail"><summary class="editor-summary"><span>Технологии</span><span id="stackCount">0</span></summary><div class="field"><label class="label" for="siteStack">Через запятую</label><input class="input" id="siteStack" placeholder="Python, FastAPI, PostgreSQL"></div></details><details class="editor-detail"><summary class="editor-summary"><span>Ссылки</span><span id="linksCount">0</span></summary><div class="field"><label class="label" for="siteLinks">Одна ссылка на строку: Название | URL</label><textarea class="input" id="siteLinks" placeholder="GitHub | https://github.com/…"></textarea></div></details></div>
  </div>
  <div class="section" id="quoteManager"><div class="section-head"><h2 class="section-title">Цитаты</h2><span class="section-note" id="quotesCount">0</span></div><div class="search"><input class="input" id="quoteInput" placeholder="Новая цитата"><button class="btn blue" id="quoteAdd">Добавить</button></div><div class="quote-manager" id="quoteList"></div></div>
  <div class="section"><div class="section-head"><h2 class="section-title">Проекты</h2><button class="btn blue" id="newProjectBtn">Новый проект</button></div><div id="publicationBar" hidden><span>Изменения проектов видны только вам до публикации.</span><button class="btn blue" id="previewProjects">Предпросмотр</button></div><div id="publishPreview" hidden></div><div id="projectList"></div><div class="project-form" id="projectForm"><h3 id="projectFormTitle">Новый проект</h3><input type="hidden" id="projectId"><div class="form-grid"><div class="field"><label class="label">Название</label><input class="input" id="projectTitle"></div><div class="field"><label class="label">Статус</label><select class="input" id="projectStatus"><option value="dev">В разработке</option><option value="testing">Тестирование</option><option value="working">Работает</option><option value="stable">Стабильный</option><option value="unstable">Нестабильный</option><option value="archived">Архив</option></select></div><div class="field full"><label class="label">Подзаголовок</label><input class="input" id="projectSubtitle"></div><div class="field full"><label class="label">Описание</label><textarea class="input" id="projectDescription"></textarea></div><div class="field full"><label class="label">URL</label><input class="input" id="projectUrl" placeholder="waevue.cfd" inputmode="url" autocapitalize="off"></div><div class="field"><label class="label">Год с</label><input class="input" id="projectFrom" type="number" min="1970" max="2100"></div><div class="field"><label class="label">Год по</label><input class="input" id="projectTo" type="number" min="1970" max="2100"></div><div class="field full"><label class="label">Теги</label><input class="input" id="projectTags"></div><div class="field full"><label class="label">Обложка URL</label><input class="input" id="projectCover" placeholder="https://… или загрузите файл ниже"></div><div class="field full"><label class="label" for="projectCoverFile">Обложка из галереи · JPG, PNG или WebP до 10 МБ</label><input class="input" id="projectCoverFile" type="file" accept="image/jpeg,image/png,image/webp"></div><label class="row full"><input id="projectFeatured" type="checkbox"> <span>Показывать первым</span></label></div><p id="projectNotice" role="alert" hidden></p><div class="toolbar"><button class="btn primary" id="saveProjectBtn">Сохранить</button><button class="btn" id="cancelProjectBtn">Отмена</button></div></div></div>
  <div class="section" id="pwaSection"><div class="section-head"><h2 class="section-title">На iPhone</h2></div><p class="muted">Откройте PWA‑ссылку в Safari и выберите «Поделиться» → «На экран Домой».</p><button class="btn danger" id="logoutBtn" style="margin-top:14px;display:none">Выйти из Telegram</button></div>
  <div class="save-dock"><div class="row-sub" id="saveDockText">Все изменения сохранены</div><button class="btn" id="saveProfileDraftBtn">Черновик</button><button class="btn" id="discardProfileBtn">Отменить</button><button class="btn primary" id="saveProfileBtn">Сохранить изменения</button></div>
 </section>
</main>

<nav class="tabs" id="tabs" hidden><div class="tabs-inner">
 <div class="studio-wordmark"><img src="/assets/xass-app-icon-192.png" alt="">XASS</div>
 <div class="studio-nav-title">Основное</div>
 <div class="studio-nav-title studio-additional">Управление</div>
 <button class="tab studio-aux" data-panel="archive"><span data-symbol="archive"></span><span>Архив</span></button>
 <button class="tab studio-aux" data-panel="bot"><span data-symbol="bubble"></span><span>Бот</span></button>
 <button class="tab studio-aux" data-panel="files"><span data-symbol="folder"></span><span>Файлы ПК</span></button>
 <button class="studio-identity" data-view="site"><span id="studioBadge"></span><span><b id="studioName">Профиль</b><small>Мой профиль</small></span><span data-symbol="next"></span></button>
 <button class="tab" data-view="link"><span data-symbol="pair"></span><span>Обмен</span></button>
 <button class="tab" data-view="models"><span data-symbol="spark"></span><span>Модели</span></button>
 <button class="tab on" data-view="home"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="m3 11 9-8 9 8v9H3z"/><path d="M9 20v-6h6v6"/></svg>Главная</button>
  <button class="tab" data-view="hermes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 2a4 4 0 0 1 4 4v1a4 4 0 0 1 4 4v2a4 4 0 0 1-4 4h-1v3a2 2 0 0 1-2 2h-2a2 2 0 0 1-2-2v-3H8a4 4 0 0 1-4-4v-2a4 4 0 0 1 4-4V6a4 4 0 0 1 4-4Z"/><circle cx="9" cy="11" r="1.5" fill="currentColor"/><circle cx="15" cy="11" r="1.5" fill="currentColor"/><path d="M9 15h6"/><path d="M12 2v3M5 12H2M22 12h-3"/></svg>XASS AI</button>
<button class="tab" data-view="music"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></svg>Музыка</button>
 <button class="tab" data-view="site"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/></svg>Сайт</button>
 <button class="tab" data-view="tools"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 3v18M3 12h18"/><circle cx="12" cy="12" r="8"/></svg>Инструменты</button>
 <button class="tab" data-view="weather"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M7 17h10a4 4 0 0 0 0-8 6 6 0 0 0-11-1A4.5 4.5 0 0 0 7 17Z"/></svg>Погода</button>
</div></nav>
<section id="personalInbox" role="dialog" aria-modal="true" aria-label="Личный архив" hidden></section>
<script src="/assets/miniapp-inbox.js?v=0225"></script>
<script>
(()=>{'use strict';
const $=id=>document.getElementById(id), tg=window.Telegram?.WebApp, initData=tg?.initData||new URLSearchParams(location.hash.slice(1)).get('tgWebAppData')||'', demo=new URLSearchParams(location.search).get('demo')==='1';
const state={boot:null,site:null,owner:false,pwa:!initData,connection:null,pwaConfig:null,profileDirty:false,iosPairLink:'',conversations:[],activeChat:null,deletedOnly:false,editedOnly:false,mediaOnly:false,mediaObjectUrls:[],avatarObjectUrls:[],threadBefore:0,threadHasMore:false,cropImage:null,cropUrl:'',agentFilter:'all',notificationFilter:''};
let demoQuotes=[{id:'1',text:'Делаем просто, надежно и без магии.'},{id:'2',text:'Меньше слов — больше дела.'},{id:'3',text:'Хороший код объясняет себя сам.'}];
function readyTelegram() {
  const sdk = window.Telegram?.WebApp;
  if (!sdk) return;
  try { sdk.ready(); sdk.expand(); } catch(e) {}
  if (!sdk.isVersionAtLeast?.('6.1')) return;
  try { sdk.setHeaderColor(sdk.isVersionAtLeast('6.9') ? '#000000' : 'bg_color'); } catch(e) {}
  try { sdk.setBackgroundColor('#000000'); } catch(e) {}
}
if (tg) readyTelegram();
else document.querySelector('script[src^="https://telegram.org/js/telegram-web-app.js"]')?.addEventListener('load',readyTelegram,{once:true});
const esc=value=>String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
function copyText(value){const text=String(value||'');if(navigator.clipboard?.writeText)return navigator.clipboard.writeText(text);const area=document.createElement('textarea');area.value=text;area.style.position='fixed';area.style.opacity='0';document.body.appendChild(area);area.select();try{return Promise.resolve(document.execCommand('copy'))}finally{area.remove()}}
function toast(text){$('toast').textContent=text;$('toast').classList.add('show');clearTimeout(toast.t);toast.t=setTimeout(()=>$('toast').classList.remove('show'),2600)}
function haptic(kind='light'){try{tg?.HapticFeedback?.impactOccurred(kind)}catch(e){}}
function ask(text,yes){
  if(ask.finish)ask.finish(false);
  const focus=document.activeElement, surfaces=[$('app'),$('tabs'),$('ccAgentDetail')].filter(Boolean), inert=surfaces.map(node=>node.inert);
  surfaces.forEach(node=>node.inert=true);
  $('confirmText').textContent=text;$('confirmScreen').classList.add('show');
  const onKey=event=>{
    if(event.key==='Escape'){event.preventDefault();finish(false)}
    if(event.key==='Tab'){event.preventDefault();(document.activeElement===$('confirmCancel')?$('confirmYes'):$('confirmCancel')).focus()}
  };
  const finish=value=>{
    $('confirmScreen').classList.remove('show');document.removeEventListener('keydown',onKey);
    $('confirmYes').onclick=null;$('confirmCancel').onclick=null;ask.finish=null;
    surfaces.forEach((node,index)=>node.inert=inert[index]);focus?.focus({preventScroll:true});yes(!!value);
  };
  ask.finish=finish;$('confirmYes').onclick=()=>finish(true);$('confirmCancel').onclick=()=>finish(false);
  document.addEventListener('keydown',onKey);$('confirmCancel').focus();
}
function b64bytes(value){const raw=atob(String(value||'').replace(/-/g,'+').replace(/_/g,'/')+'==='.slice((String(value||'').length+3)%4));return Uint8Array.from(raw,c=>c.charCodeAt(0))}
function bytesb64(value){const bytes=new Uint8Array(value),raw=Array.from(bytes,b=>String.fromCharCode(b)).join('');return btoa(raw).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'')}
function prepareCredentialOptions(options){const o=structuredClone(options);o.challenge=b64bytes(o.challenge);if(o.user?.id)o.user.id=b64bytes(o.user.id);for(const item of o.excludeCredentials||[])item.id=b64bytes(item.id);for(const item of o.allowCredentials||[])item.id=b64bytes(item.id);return o}
function serializeCredential(credential){const response={clientDataJSON:bytesb64(credential.response.clientDataJSON)};if(credential.response.attestationObject)response.attestationObject=bytesb64(credential.response.attestationObject);if(credential.response.authenticatorData)response.authenticatorData=bytesb64(credential.response.authenticatorData);if(credential.response.signature)response.signature=bytesb64(credential.response.signature);if(credential.response.userHandle)response.userHandle=bytesb64(credential.response.userHandle);if(credential.response.getTransports)response.transports=credential.response.getTransports();return{id:credential.id,rawId:bytesb64(credential.rawId),type:credential.type,response,clientExtensionResults:credential.getClientExtensionResults(),authenticatorAttachment:credential.authenticatorAttachment||null}}
async function passkeyAuthenticate(purpose='login',binding={}){if(!window.PublicKeyCredential)throw new Error('Это устройство не поддерживает Passkey');const start=await pwaApi('passkeys/login/options',{method:'POST',body:{purpose,binding}});if(start.status!==200||!start.data?.ok)throw new Error(start.data?.detail||'Не удалось начать проверку');const credential=await navigator.credentials.get({publicKey:prepareCredentialOptions(start.data.options)});const done=await pwaApi('passkeys/login/verify',{method:'POST',body:{transaction:start.data.transaction,credential:serializeCredential(credential)}});if(done.status!==200||!done.data?.ok)throw new Error(done.data?.detail||'Passkey отклонён');return done.data}
function workspaceFilename(value){let name=String(value||'').replace(/\\/g,'/').split('/').pop().trim();name=name.replace(/[\x00-\x1f<>:\"/\\|?*]+/g,'_').replace(/^[ .]+|[ .]+$/g,'');return(name||'xass-file.bin').slice(0,180)}
function agentActionBinding(source,command,payload={}){
 const agent=(state.boot?.sources||[]).find(item=>item.source_name===source);
 if(!agent||!Number.isSafeInteger(agent.id)||agent.id<=0)throw new Error('Обновите список устройств перед подтверждением');
 payload=JSON.parse(JSON.stringify(payload));
 if(['reboot','shutdown'].includes(command))payload.delay_sec=Number(payload.delay_sec||0);
 if(['files_list','file_download','file_delete','file_upload'].includes(command)){payload={root:String(payload.root||'').trim().toLowerCase(),path:String(payload.path||'').replace(/\\/g,'/').trim().replace(/^\/+|\/+$/g,'').split('/').filter(p=>p!==''&&p!=='.').join('/')};if(command==='file_upload')payload.filename=workspaceFilename(arguments[2]?.filename)}
 return{source_id:agent.id,command,payload};
}
async function passkeyAction(purpose,binding){
 if(!state.pwa)return'';
 if(!(state.boot?.passkeys||[]).length)throw new Error('Сначала добавьте Face ID / Passkey в разделе iPhone и веб-приложение');
 if(binding===undefined){
  binding={};
  if(purpose.startsWith('agent:')){const parts=purpose.split(':');binding=agentActionBinding(parts.slice(2).join(':'),parts[1]);}
  if(purpose.startsWith('scenario:')){const id=purpose.slice(9),item=(state.boot?.scenarios||[]).find(x=>x.id===id);if(!item)throw new Error('Обновите сценарии перед подтверждением');binding={scenario_id:id,actions:item.actions||[],devices:item.devices||[],delay_sec:item.delay_sec||0};}
 }
 const result=await passkeyAuthenticate(purpose,JSON.parse(JSON.stringify(binding)));return result.action_proof||'';
}
function demoBoot(){return{ok:true,app_version:'0.16.0',user:{id:42,first_name:'Владелец',is_owner:true},metrics:{cpu_percent:18,ram_used_percent:43,disk_used_percent:61},status:{now_listening:'M83 — Midnight City',now_source:'pc_agent',now_source_label:'PC',weather:'Москва: 24.1°C, малооблачно, ощущается как 25.2°C, ветер 2.7 м/с',discord_tag:'owner',vk_connected:false},settings:{save_mode:'SAVE_FULL',quiet_enabled:true,away_enabled:false,away_message:'Привет, я сейчас не в сети. Сообщение сохранено — отвечу, как смогу.',service_base_url:location.origin},sources:[{source_name:'Домашний ПК',source_type:'PC_AGENT',is_online:true,last_seen_at:new Date().toISOString(),agent_version:'0.16.0',archive_enabled:true,last_payload:{platform:'Windows',metrics:{cpu_percent:21,ram_used_percent:46,disk_used_percent:57,net_rx_mb:1824,net_tx_mb:640},active_app:'XASS',archive_status:{cursor:126}}},{source_name:'Рабочий ноутбук',source_type:'PC_AGENT',is_online:true,last_seen_at:new Date(Date.now()-42000).toISOString(),agent_version:'0.16.0',archive_enabled:false,last_payload:{platform:'Windows',metrics:{cpu_percent:12,ram_used_percent:39,disk_used_percent:44}}},{source_name:'iPhone',source_type:'IPHONE',is_online:false,last_seen_at:new Date(Date.now()-3600000).toISOString(),agent_version:'1.0.0',last_payload:{platform:'iOS'}}],services:{nginx:'active',postgresql:'active'},windows_installer:{available:true,version:'0.16.0',size:21502586,file_name:'XASS-Setup.exe',fallback_url:'https://github.com/lucifervalter-a11y/XASS/releases/download/agent-latest/XASS-Setup.exe'},archive:{messages:128,deleted:7,media:19,targets:1},passkeys:[],vk_app_id:''}}
function demoApi(path,opts={}){let data={ok:true};if(path==='bootstrap')data=demoBoot();else if(path.startsWith('music'))data={ok:true,artist:'M83',title:'Midnight City',album:'Hurry Up, We’re Dreaming',artwork_url:'',links:{VK:'#',Shazam:'#','Apple Music':'#',Google:'#','Yandex Music':'#'}};else if(path==='site')data={ok:true,can_edit:true,public_url:'/profile.php',profile:{name:'XASS',username:'lucifervalter',title:'Системы, которые остаются живыми.',bio:'Собираю ботов, сервисы и интерфейсы — от идеи до работающего продакшена.',telegram_url:'https://t.me/lucifervalter',avatar_url:'',quote:demoQuotes[0].text,stack:['Python','FastAPI','PostgreSQL'],links:[{label:'GitHub',url:'https://github.com/lucifervalter-a11y'},{label:'Steam',url:'https://steamcommunity.com/'}]},projects:[{id:'xass',title:'XASS',status:'live',description:'Личный центр управления.',years:{from:2025,to:2026},tags:['Python'],cover:{src:''}},{id:'portfolio',title:'Portfolio',status:'live',description:'Публичная визитка.',years:{from:2026,to:2026},tags:['PHP'],cover:{src:''}}]};else if(path==='conversations')data={ok:true,archive:{messages:128,deleted:7,media:19,targets:1},chats:[{chat_id:42,title:'Алексей',count:84,deleted:6,last_text:'Сообщение было удалено'},{chat_id:73,title:'Рабочий чат',count:44,deleted:1,last_text:'Финальная версия готова'}]};else if(path.startsWith('conversations/'))data={ok:true,has_more:false,messages:[{id:1,direction:'incoming',date:new Date(Date.now()-60000).toISOString(),from_username:'alex',text:'Привет, проверь архив',deleted:false,edited:false,media:[],revisions:[{event:'create',text:'Привет, проверь архив',date:new Date(Date.now()-60000).toISOString()}]},{id:2,direction:'incoming',date:new Date().toISOString(),from_username:'alex',text:'Это сообщение удалили, но XASS его сохранил.',deleted:true,edited:true,media:[],revisions:[{event:'create',text:'Черновик',date:new Date(Date.now()-30000).toISOString()},{event:'edit',text:'Это сообщение удалили, но XASS его сохранил.',date:new Date(Date.now()-15000).toISOString()},{event:'delete',text:'Это сообщение удалили, но XASS его сохранил.',date:new Date().toISOString()}]}]};else if(path.startsWith('logs'))data={ok:true,logs:[{chat_title:'XASS',direction:'system',text:'Heartbeat получен',date:new Date().toISOString()}]};else if(path==='quotes'&&(!opts.method||opts.method==='GET'))data={ok:true,quotes:demoQuotes};else if(path==='quotes'&&opts.method==='POST'){demoQuotes.push({id:String(Date.now()),text:opts.body?.text||''});data={ok:true,quotes:demoQuotes}}else if(path.startsWith('quotes/')&&opts.method==='DELETE'){demoQuotes=demoQuotes.filter(x=>x.id!==decodeURIComponent(path.split('/')[1]));data={ok:true,quotes:demoQuotes}}else if(path.startsWith('quotes/')&&opts.method==='PUT'){const id=decodeURIComponent(path.split('/')[1]),item=demoQuotes.find(x=>x.id===id);if(item)item.text=opts.body?.text||item.text;data={ok:true,quotes:demoQuotes}}else if(path==='agents/pair-code')data={ok:true,code:'XASS2048',ttl_minutes:15,server_url:location.origin,connection:{format:'xass-connect',version:1,server_url:location.origin,pair_code:'XASS2048',auto_update:true}};else if(path==='pwa/pair-link')data={ok:true,public_url:location.origin,link:location.origin+'/miniapp.php?standalone=1#pair=xpw_demo',ttl_minutes:10,menu_update_scheduled:true};else if(path==='update-status')data={ok:true,has_updates:true,commits:[{subject:'UI and PWA'}]};else if(path==='run-update'||path==='restart')data={ok:true,restart_scheduled:false,steps:['Готово']};else if(path.includes('/commands'))data={ok:true,command:{status:'pending'}};else if(path==='setting')data={ok:true,settings:state.boot.settings,status:state.boot.status};else if(path==='vk-url')data={ok:true,url:'#'};return Promise.resolve({status:200,data})}
function api(path,opts={}){if(demo)return demoApi(path,opts);const headers=new Headers(opts.headers||{}),options={...opts};if(initData)headers.set('X-Telegram-Init-Data',initData);if(options.body&&typeof options.body!=='string'){headers.set('Content-Type','application/json');options.body=JSON.stringify(options.body)}return XassHttp.json('/proxy.php?_p='+encodeURIComponent('/api/mini/'+path),{...options,headers,credentials:'include',envelope:true})}
async function pwaApi(path,opts={}){if(demo&&path==='config')return{status:200,data:{ok:true,authenticated:false,bot_username:'xass_bot',login_ready:true,domain:location.hostname,domain_verification:'telegram_only',requirements:{bot_token:true,bot_username:true,owner_user_id:true,https:true}}};const headers=new Headers(opts.headers||{}),options={...opts};if(initData)headers.set('X-Telegram-Init-Data',initData);if(options.body&&typeof options.body!=='string'){headers.set('Content-Type','application/json');options.body=JSON.stringify(options.body)}return XassHttp.json('/proxy.php?_passthrough=1&_p='+encodeURIComponent('/api/pwa/'+path),{...options,headers,credentials:'include'})}
const passkeyNameInput=document.createElement('input');passkeyNameInput.id='passkeyDeviceName';passkeyNameInput.className='input';passkeyNameInput.maxLength=120;passkeyNameInput.placeholder='Название устройства, например «Мой iPhone»';passkeyNameInput.style.marginTop='12px';$('registerPasskeyBtn').before(passkeyNameInput);const revokePairBtn=document.createElement('button');revokePairBtn.id='revokePairBtn';revokePairBtn.className='btn danger';revokePairBtn.textContent='Отозвать код';$('copyPairBtn').after(revokePairBtn);const logoutAllBtn=document.createElement('button');logoutAllBtn.id='logoutAllBtn';logoutAllBtn.className='btn danger';logoutAllBtn.style.marginTop='8px';logoutAllBtn.style.display='none';logoutAllBtn.textContent='Выйти на всех устройствах';$('logoutBtn').after(logoutAllBtn);const installPwaBtn=document.createElement('button');installPwaBtn.id='installPwaBtn';installPwaBtn.className='btn blue';installPwaBtn.textContent='Добавить на экран Домой';$('sharePwaBtn').after(installPwaBtn);let deferredInstallPrompt=null;window.addEventListener('beforeinstallprompt',event=>{event.preventDefault();deferredInstallPrompt=event;installPwaBtn.classList.add('primary')});window.addEventListener('appinstalled',()=>{deferredInstallPrompt=null;installPwaBtn.textContent='XASS установлен';installPwaBtn.disabled=true});installPwaBtn.onclick=async()=>{if(deferredInstallPrompt){await deferredInstallPrompt.prompt();deferredInstallPrompt=null;return}toast(/iPhone|iPad/i.test(navigator.userAgent)?'В Safari нажмите «Поделиться» → «На экран Домой»':'Откройте меню браузера и выберите «Установить приложение»')};
const backupPassword=document.createElement('input');backupPassword.id='configPassword';backupPassword.className='input';backupPassword.type='password';backupPassword.autocomplete='new-password';backupPassword.minLength=8;backupPassword.maxLength=256;backupPassword.placeholder='Пароль резервной копии — минимум 8 символов';$('configExportBtn').parentElement.before(backupPassword);const backupPreview=document.createElement('div');backupPreview.id='configPreview';backupPreview.className='row-sub';backupPreview.style.marginTop='10px';$('configImportFile').before(backupPreview);
const diagnosticResult=document.createElement('pre');diagnosticResult.id='diagnosticResult';diagnosticResult.className='row-sub mono';diagnosticResult.style.cssText='white-space:pre-wrap;margin:10px 0';$('copyDiag').before(diagnosticResult);const diagnosticTools=document.createElement('div');diagnosticTools.className='toolbar';diagnosticTools.innerHTML='<button class="btn" data-diag-action="test-notification">Тест уведомления</button><button class="btn" data-diag-action="test_agent">Тест агента</button><button class="btn" data-diag-action="check_migrations">Проверить миграции</button><button class="btn" data-diag-action="clear_update_cache">Очистить временный кэш</button><button class="btn danger" data-diag-action="restart_backend">Перезапустить backend</button><button class="btn danger" data-diag-action="rollback_update">Откатить обновление</button>';$('copyDiag').before(diagnosticTools);
const auditFilters=document.createElement('div');auditFilters.className='form-grid';auditFilters.style.marginBottom='12px';auditFilters.innerHTML='<input class="input" id="auditDevice" placeholder="Устройство"><input class="input" id="auditAction" placeholder="Тип действия"><select class="input" id="auditSource"><option value="">Все источники</option><option value="telegram">Telegram</option><option value="pwa">PWA</option><option value="pc">Windows</option><option value="api">API</option><option value="scheduler">Расписание</option></select><select class="input" id="auditResult"><option value="">Все результаты</option><option value="success">Успешно</option><option value="completed">Выполнено</option><option value="failed">Ошибка</option><option value="cancelled">Отменено</option></select><input class="input" id="auditFrom" type="datetime-local"><input class="input" id="auditTo" type="datetime-local"><button class="btn blue full" id="auditApply">Применить фильтры</button>';$('actionAuditList').before(auditFilters);
function metricHtml(m={}){return[['CPU',m.cpu_percent],['Память',m.ram_used_percent],['Диск',m.disk_used_percent]].map(([name,v])=>{v=Math.max(0,Math.min(100,Number(v)||0));return'<div class="metric"><div class="metric-name">'+name+'</div><div class="metric-value">'+Math.round(v)+'%</div><div class="metric-bar"><i style="width:'+v+'%"></i></div></div>'}).join('')}
function age(iso){if(!iso)return'нет данных';const sec=Math.max(0,(Date.now()-new Date(iso).getTime())/1000);return sec<60?Math.round(sec)+' сек назад':sec<3600?Math.floor(sec/60)+' мин назад':Math.floor(sec/3600)+' ч назад'}
function versionAtLeast(value,wanted){const a=String(value||'0').split('.').map(Number),b=wanted.split('.').map(Number);for(let i=0;i<3;i++){if((a[i]||0)>(b[i]||0))return true;if((a[i]||0)<(b[i]||0))return false}return true}
function isPc(item){return /pc|windows/i.test(String(item.source_type||'')+' '+String(item.last_payload?.platform||''))}
function valueText(value,suffix=''){const n=Number(value);return Number.isFinite(n)?Math.round(n*10)/10+suffix:'—'}
function deviceHtml(list,actions=false){return(list||[]).map(item=>{const pc=isPc(item),old=pc&&!versionAtLeast(item.agent_version,'0.6.0'),p=item.last_payload||{},m=p.metrics||{},a=p.archive_status||{},cmd=item.latest_command||{},cmdResult=cmd.result||{},archiveText=item.archive_enabled?((a.pending_retry?'повторная доставка':'синхронизирован')+' · '+valueText(a.cursor,' событий')+(a.free_bytes?' · '+valueText(a.free_bytes/1073741824,' ГБ свободно'):'')):'выключен',versionText='агент '+esc(item.agent_version||'0.0.0')+(item.agent_revision?' · '+esc(String(item.agent_revision).slice(0,10)):'')+(p.server_version_seen?' · сервер '+esc(p.server_version_seen):'');return'<div class="row"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'+(pc?'<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/>':'<rect x="4" y="3" width="16" height="7" rx="2"/><rect x="4" y="14" width="16" height="7" rx="2"/>')+'</svg><div class="row-main"><div class="row-title">'+esc(item.source_name)+'</div><div class="row-sub">v'+esc(item.agent_version||'0.0.0')+' · '+age(item.last_seen_at)+'</div>'+(old?'<div class="warning">Для блокировки установите свежий агент.</div>':'')+(actions&&state.owner?'<div class="device-actions"><button class="btn blue agent-command" data-source="'+esc(item.source_name)+'" data-command="update">Обновить</button><button class="btn agent-command" data-source="'+esc(item.source_name)+'" data-command="restart">Перезапустить</button>'+(pc?'<button class="btn danger agent-command" data-source="'+esc(item.source_name)+'" data-command="lock">Заблокировать экран</button><button class="btn archive-toggle" data-source="'+esc(item.source_name)+'" data-enabled="'+(!item.archive_enabled)+'">'+(item.archive_enabled?'Не хранить архив':'Хранить архив здесь')+'</button>':'')+'</div>':'')+(actions?'<details class="agent-details"><summary>Статистика агента</summary><div class="agent-grid"><div class="agent-stat"><span>CPU</span><b>'+valueText(m.cpu_percent,'%')+'</b></div><div class="agent-stat"><span>Память</span><b>'+valueText(m.ram_used_percent,'%')+' · '+valueText(m.ram_used_mb,' МБ')+'</b></div><div class="agent-stat"><span>Диск</span><b>'+valueText(m.disk_used_percent,'%')+' · '+valueText(m.disk_used_gb,' ГБ')+'</b></div><div class="agent-stat"><span>Сеть</span><b>↓ '+valueText(m.net_rx_mb,' МБ')+' · ↑ '+valueText(m.net_tx_mb,' МБ')+'</b></div><div class="agent-stat"><span>Задержка</span><b>'+valueText(m.heartbeat_latency_ms,' мс')+'</b></div><div class="agent-stat"><span>Heartbeat</span><b>'+esc(age(item.last_seen_at))+'</b></div><div class="agent-stat wide"><span>Версии</span><b>'+versionText+'</b></div><div class="agent-stat"><span>Активность</span><b>'+esc(p.active_app||'нет данных')+'</b></div><div class="agent-stat"><span>Локальный архив</span><b>'+archiveText+'</b></div><div class="agent-stat wide"><span>Последняя команда</span><b>'+(cmd.command?esc(cmd.command+' · '+cmd.status+(cmdResult.message?' · '+cmdResult.message:'')):'нет команд')+'</b></div>'+(p.last_error?'<div class="agent-stat wide error"><span>Последняя ошибка'+(p.last_error_at?' · '+esc(age(p.last_error_at)):'')+'</span><b>'+esc(p.last_error)+'</b></div>':'')+(a.last_error?'<div class="agent-stat wide error"><span>Ошибка синхронизации архива</span><b>'+esc(a.last_error)+'</b></div>':'')+'</div></details>':'')+'</div><span class="status '+(item.is_online?'':'off')+'">'+(item.is_online?'В сети':'Offline')+'</span></div>'}).join('')||'<div class="empty">Устройства ещё не подключены.</div>'}
const agentAttentionLabels={offline:'нет связи',high_cpu:'высокая загрузка CPU',high_ram:'заканчивается память',low_disk:'заканчивается место',agent_error:'ошибка агента',archive_error:'ошибка архива',update_available:'доступно обновление'};
function enhanceAgentActions(list=[]){document.querySelectorAll('#deviceList .row').forEach((row,index)=>{const item=list[index],actions=row.querySelector('.device-actions');if(!item)return;const reasons=(item.attention_reasons||[]).map(x=>agentAttentionLabels[x]||x);if(reasons.length){const note=document.createElement('div');note.className='attention-note';note.textContent='Требует внимания: '+reasons.join(', ');row.querySelector('.row-main')?.insertBefore(note,row.querySelector('.agent-details'));const badge=row.querySelector('.status');if(item.is_online&&badge){badge.classList.add('warn');badge.textContent='Внимание'}}if(!actions||actions.dataset.enhanced==='1')return;actions.dataset.enhanced='1';const source=esc(item.source_name),button=(command,label,kind='')=>'<button class="btn '+kind+' agent-command" data-source="'+source+'" data-command="'+command+'">'+label+'</button>';let html=button('ping','Проверить связь')+button('check_update','Проверить обновление')+'<button class="btn agent-command-history" data-source="'+source+'">История команд</button>';if(isPc(item))html+=button('sleep','Сон','danger')+button('reboot','Перезагрузить ПК','danger')+button('shutdown','Выключить ПК','danger')+button('open_archive','Открыть архив')+button('cleanup_archive','Очистить медиа','danger');actions.insertAdjacentHTML('afterbegin',html);actions.querySelector('.agent-command-history').onclick=event=>loadAgentCommandHistory(item.source_name,event.currentTarget.closest('.row'))})}
function filteredAgents(){const list=state.boot?.sources||[];if(state.agentFilter==='online')return list.filter(x=>x.is_online);if(state.agentFilter==='offline')return list.filter(x=>!x.is_online);if(state.agentFilter==='attention')return list.filter(x=>x.requires_attention);if(state.agentFilter==='update')return list.filter(x=>x.requires_update);return list}
function renderDeviceList(){const list=filteredAgents();$('deviceList').innerHTML=deviceHtml(list,true);enhanceAgentActions(list);bindCommands();document.querySelectorAll('[data-agent-filter]').forEach(btn=>btn.classList.toggle('on',btn.dataset.agentFilter===state.agentFilter))}
function renderSystemStatus(items={}){const labels={backend:'Backend',database:'База данных',telegram_bot:'Telegram-бот',public_site:'Публичный сайт',interface:'Интерфейс'};$('systemStatusList').innerHTML=Object.entries(items).map(([key,item])=>{const ok=!!item.available,label=labels[key]||key,detail=[item.version,item.http_status?'HTTP '+item.http_status:'',item.latency_ms!=null?item.latency_ms+' мс':''].filter(Boolean).join(' · ');return'<div class="row"><div class="row-main"><div class="row-title">'+esc(label)+'</div>'+(detail?'<div class="row-sub">'+esc(detail)+'</div>':'')+'</div><span class="status '+(ok?'':'off')+'">'+esc(ok?'Работает':item.status||'Недоступен')+'</span></div>'}).join('')||'<div class="empty">Состояние компонентов недоступно.</div>'}
const notificationLabels={agent_connected:'Новый агент',agent_offline:'Агент отключился',agent_recovered:'Агент вернулся',high_load:'Высокая нагрузка',low_disk:'Мало места',archive_error:'Ошибка архива',media_error:'Ошибка медиа',update_available:'Доступно обновление',update_completed:'Обновление завершено',update_rollback:'Обновление откатилось',dangerous_command:'Опасная команда',new_login:'Новый вход',passkey_registered:'Новый Passkey',pair_code_created:'Код привязки',auth_failed:'Ошибка входа',automation_rule:'Правило автоматизации'};
function renderNotificationPreferences(list=[],pushSupported=false){$('notificationPreferences').innerHTML=list.map(item=>'<div class="preference-row" data-preference="'+esc(item.event_type)+'"><div><div class="row-title">'+esc(notificationLabels[item.event_type]||item.event_type)+'</div><div class="channel-list"><label><input type="checkbox" data-channel="internal" '+(item.channels.includes('internal')?'checked':'')+'> Внутри XASS</label><label><input type="checkbox" data-channel="telegram" '+(item.channels.includes('telegram')?'checked':'')+'> Telegram</label><label title="'+(pushSupported?'Push доступен в установленном PWA':'Администратор должен настроить VAPID на сервере')+'"><input type="checkbox" data-channel="push" '+(item.channels.includes('push')?'checked':'')+(pushSupported?'':' disabled')+'> Push</label><label><input type="checkbox" data-quiet '+(item.quiet_hours?'checked':'')+'> соблюдать тихие часы</label></div></div><div class="preference-controls"><select class="input" data-priority><option value="info" '+(item.priority==='info'?'selected':'')+'>info</option><option value="success" '+(item.priority==='success'?'selected':'')+'>success</option><option value="warning" '+(item.priority==='warning'?'selected':'')+'>warning</option><option value="critical" '+(item.priority==='critical'?'selected':'')+'>critical</option></select><button class="btn notification-pref-save">Сохранить</button></div></div>').join('');document.querySelectorAll('.notification-pref-save').forEach(btn=>btn.onclick=async()=>{const row=btn.closest('[data-preference]'),channels=[...row.querySelectorAll('[data-channel]:checked')].map(x=>x.dataset.channel);btn.disabled=true;try{const r=await api('notifications/preferences',{method:'PUT',body:{event_type:row.dataset.preference,channels,priority:row.querySelector('[data-priority]').value,quiet_hours:row.querySelector('[data-quiet]').checked}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось сохранить');toast('Настройка уведомлений сохранена')}catch(e){toast(e.message)}finally{btn.disabled=false}})}
function renderNotifications(data={}){const items=data.items||[];state.pushPublicKey=data.push_public_key||'';$('notificationCount').textContent=data.unread_count?data.unread_count+' новых':'';$('notificationList').innerHTML=items.map(item=>'<div class="row notification-item '+(item.status==='new'||item.status==='action'?'new':'')+'"><span class="notification-priority '+esc(item.priority)+'"></span><div class="row-main"><div class="row-title">'+esc(item.title)+'</div><div class="row-sub">'+esc(item.message)+'</div><div class="log-meta" style="margin-top:7px"><span>'+esc(notificationLabels[item.event_type]||item.event_type)+(item.device?' · '+esc(item.device):'')+'</span><span>'+new Date(item.created_at).toLocaleString('ru-RU')+'</span></div><div class="notification-actions">'+(item.status!=='read'?'<button class="btn notification-read" data-id="'+item.id+'">Прочитано</button>':'')+'<button class="btn notification-hide" data-id="'+item.id+'">Скрыть</button></div></div><span class="status '+(item.status==='action'?'warn':'')+'">'+esc(item.status==='action'?'Действие':item.status==='read'?'Прочитано':'Новое')+'</span></div>').join('')||'<div class="empty">Здесь пока спокойно — новых событий нет.</div>';renderNotificationPreferences(data.preferences||[],!!data.push_supported);refreshPushButton(!!data.push_supported);document.querySelectorAll('.notification-read').forEach(btn=>btn.onclick=()=>api('notifications/'+btn.dataset.id+'/read',{method:'POST'}).then(()=>loadNotifications()));document.querySelectorAll('.notification-hide').forEach(btn=>btn.onclick=()=>api('notifications/'+btn.dataset.id,{method:'DELETE'}).then(()=>loadNotifications()))}
function vapidKeyBytes(value){const padding='='.repeat((4-value.length%4)%4),base64=(value+padding).replace(/-/g,'+').replace(/_/g,'/'),raw=atob(base64),bytes=new Uint8Array(raw.length);for(let i=0;i<raw.length;i++)bytes[i]=raw.charCodeAt(i);return bytes}
async function refreshPushButton(serverReady){const button=$('pushEnableBtn');if(!serverReady||!('serviceWorker'in navigator)||!('PushManager'in window)||!('Notification'in window)){button.style.display='none';return}button.style.display='block';try{const registration=await navigator.serviceWorker.ready,subscription=await registration.pushManager.getSubscription();state.pushSubscription=subscription;button.textContent=subscription?'Отключить push на этом устройстве':'Включить push в PWA';button.classList.toggle('danger',!!subscription)}catch(e){button.textContent='Push недоступен в этом режиме'}}
$('pushEnableBtn').onclick=async function(){this.disabled=true;try{const registration=await navigator.serviceWorker.ready,current=await registration.pushManager.getSubscription();if(current){const endpoint=current.endpoint,r=await api('push/subscribe',{method:'DELETE',body:{endpoint}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось удалить подписку');await current.unsubscribe();toast('Push на этом устройстве отключён');await refreshPushButton(true);return}if(!state.pwa&&!matchMedia('(display-mode: standalone)').matches)throw new Error('Сначала добавьте XASS на экран Домой и откройте установленное приложение');const permission=await Notification.requestPermission();if(permission!=='granted')throw new Error('Разрешение на уведомления не выдано');const subscription=await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:vapidKeyBytes(state.pushPublicKey)}),r=await api('push/subscribe',{method:'POST',body:subscription.toJSON()});if(!r.data?.ok){await subscription.unsubscribe();throw new Error(r.data?.detail||'Сервер не сохранил push-подписку')}toast('Push-уведомления включены');await refreshPushButton(true)}catch(e){toast(e.message||'Push недоступен')}finally{this.disabled=false}};
async function loadNotifications(){try{const query=state.notificationFilter?'?status_filter='+encodeURIComponent(state.notificationFilter):'',r=await api('notifications'+query);if(!r.data?.ok)throw new Error(r.data?.detail||'Уведомления недоступны');renderNotifications(r.data)}catch(e){$('notificationList').innerHTML='<div class="empty">'+esc(e.message||'Не удалось загрузить уведомления')+' <button class="btn" id="notificationsRetry">Повторить</button></div>';$('notificationsRetry')?.addEventListener('click',loadNotifications)}}
document.querySelectorAll('[data-agent-filter]').forEach(btn=>btn.onclick=()=>{state.agentFilter=btn.dataset.agentFilter||'all';renderDeviceList()});
document.querySelectorAll('[data-notification-filter]').forEach(btn=>btn.onclick=()=>{state.notificationFilter=btn.dataset.notificationFilter||'';document.querySelectorAll('[data-notification-filter]').forEach(x=>x.classList.toggle('on',x===btn));loadNotifications()});
$('notificationsReadAll').onclick=async()=>{await api('notifications/read-all',{method:'POST'});loadNotifications()};
function renderSettings(s={}){const modes={SAVE_OFF:'Выключено',SAVE_BASIC:'Базовый',SAVE_FULL:'Полный + медиа',SAVE_PRIVATE_ONLY:'Только личные',SAVE_GROUPS_ONLY:'Только группы'};$('saveModeDesc').textContent=modes[s.save_mode]||s.save_mode||'—';$('quietToggle').classList.toggle('on',!!s.quiet_enabled);$('quietDesc').textContent=s.quiet_enabled?'Включены':'Выключены';$('awayToggle').classList.toggle('on',!!s.away_enabled);$('awayDesc').textContent=s.away_enabled?'Автоответ включён':'Выключен';$('awayMessage').value=s.away_message||'';if(!$('pwaPublicUrl').value)$('pwaPublicUrl').value=s.service_base_url||location.origin;updateAwayCount()}
function renderScenarioDevices(){const devices=(state.boot?.sources||[]).filter(isPc);$('scenarioDevices').innerHTML=devices.map(x=>'<label><input type="checkbox" data-scenario-device="'+esc(x.source_name)+'"> '+esc(x.source_name)+'</label>').join('')||'<span class="muted">Сначала подключите Windows-агент.</span>'}
function renderScenarios(list=[]){const actionNames={away_on:'Не в сети',away_off:'Вернулся',quiet_on:'Тихие часы',quiet_off:'Обычный режим',check_all:'Проверка ПК',lock_all:'Блокировка ПК',update_all:'Обновление ПК'};$('scenarioList').innerHTML=(list||[]).map(x=>{const meta=[(x.actions||[]).map(a=>actionNames[a]||a).join(' → '),(x.devices||[]).length?(x.devices||[]).join(', '):'все устройства',x.delay_sec?x.delay_sec+' сек. между шагами':'',x.schedule?'ежедневно '+x.schedule:''].filter(Boolean).join(' · ');return'<div class="row"><span class="notification-priority" style="background:'+esc(x.color||'#376dff')+'"></span><div class="row-main"><div class="row-title">'+esc(x.name)+(x.enabled===false?' · выключен':'')+'</div><div class="row-sub">'+esc(meta)+'</div><div class="scenario-history-panel" data-history-panel="'+esc(x.id)+'"></div></div><div class="device-actions"><button class="btn blue scenario-run" '+(x.enabled===false?'disabled':'')+' data-id="'+esc(x.id)+'" data-danger="'+((x.actions||[]).some(a=>a==='lock_all'||a==='update_all'))+'">Запустить</button><button class="btn scenario-history" data-id="'+esc(x.id)+'">История</button>'+(!x.builtin?'<button class="btn scenario-toggle" data-id="'+esc(x.id)+'">'+(x.enabled===false?'Включить':'Выключить')+'</button><button class="btn danger scenario-delete" data-id="'+esc(x.id)+'">Удалить</button>':'')+'</div></div>'}).join('')||'<div class="empty">Сценариев пока нет.</div>';document.querySelectorAll('.scenario-run').forEach(button=>button.onclick=()=>ask('Запустить сценарий?',ok=>ok&&runScenario(button.dataset.id,button.dataset.danger==='true')));document.querySelectorAll('.scenario-history').forEach(button=>button.onclick=()=>loadScenarioHistory(button.dataset.id));document.querySelectorAll('.scenario-toggle').forEach(button=>button.onclick=async()=>{const item=(state.boot.scenarios||[]).find(x=>x.id===button.dataset.id);if(!item)return;const r=await api('scenarios',{method:'POST',body:{id:item.id,name:item.name,icon:item.icon||'bolt',color:item.color||'#376dff',devices:item.devices||[],actions:item.actions||[],delay_sec:item.delay_sec||0,schedule:item.schedule||'',enabled:item.enabled===false}});if(r.data?.ok){state.boot.scenarios=r.data.scenarios||[];renderScenarios(state.boot.scenarios)}else toast(r.data?.detail||'Не удалось изменить сценарий')});document.querySelectorAll('.scenario-delete').forEach(button=>button.onclick=()=>ask('Удалить пользовательский сценарий?',ok=>ok&&api('scenarios/'+encodeURIComponent(button.dataset.id),{method:'DELETE'}).then(r=>{if(r.data?.ok){state.boot.scenarios=r.data.scenarios||[];renderScenarios(state.boot.scenarios);toast('Сценарий удалён')}else toast(r.data?.detail||'Не удалось удалить')})))}
async function loadScenarioHistory(id){const panel=document.querySelector('[data-history-panel="'+CSS.escape(id)+'"]');if(!panel)return;panel.innerHTML='<div class="row-sub">Загрузка истории…</div>';try{const r=await api('scenarios/'+encodeURIComponent(id)+'/history');if(!r.data?.ok)throw new Error(r.data?.detail||'История недоступна');panel.innerHTML=(r.data.history||[]).map(item=>{const p=item.payload||{},steps=p.steps||[];return'<div class="log"><div class="log-meta"><span>'+esc(p.channel||'XASS')+'</span><span>'+new Date(item.created_at).toLocaleString('ru-RU')+'</span></div><div class="log-text">'+esc(steps.map(x=>(actionNamesGlobal[x.action]||x.action)+': '+x.status).join(' · ')||'Выполнено')+'</div></div>'}).join('')||'<div class="row-sub">Запусков ещё не было.</div>'}catch(e){panel.innerHTML='<div class="warning">'+esc(e.message)+'</div>'}}
const actionNamesGlobal={away_on:'Не в сети',away_off:'Вернулся',quiet_on:'Тихие часы',quiet_off:'Обычный режим',check_all:'Проверка ПК',lock_all:'Блокировка ПК',update_all:'Обновление ПК'};
async function runScenario(id,dangerous){try{const proof=dangerous?await passkeyAction('scenario:'+id):'',r=await api('scenarios/'+encodeURIComponent(id)+'/run',{method:'POST',headers:{'X-XASS-Action-Proof':proof}});if(!r.data?.ok)throw new Error(r.data?.detail||'Сценарий не выполнен');const skipped=r.data.skipped_offline||[];toast(skipped.length?'Выполнено, offline пропущены: '+skipped.join(', '):'Сценарий выполнен');await loadBoot()}catch(e){if(e?.name!=='NotAllowedError')toast(e.message||'Сценарий отменён')}}
$('scenarioSaveBtn').onclick=async function(){const name=$('scenarioName').value.trim(),actions=[['scenarioAway','away_on'],['scenarioReturn','away_off'],['scenarioQuiet','quiet_on'],['scenarioQuietOff','quiet_off'],['scenarioCheck','check_all'],['scenarioLock','lock_all'],['scenarioUpdate','update_all']].filter(([id])=>$(id).checked).map(([,action])=>action),devices=[...document.querySelectorAll('[data-scenario-device]:checked')].map(x=>x.dataset.scenarioDevice);if(!name)return toast('Введите название сценария');if(!actions.length)return toast('Выберите хотя бы одно действие');this.disabled=true;try{const r=await api('scenarios',{method:'POST',body:{name,icon:$('scenarioIcon').value||'bolt',color:$('scenarioColor').value,devices,actions,delay_sec:Number($('scenarioDelay').value||0),schedule:$('scenarioSchedule').value||'',enabled:$('scenarioEnabled').checked}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось сохранить сценарий');state.boot.scenarios=r.data.scenarios||[];renderScenarios(state.boot.scenarios);$('scenarioName').value='';for(const id of ['scenarioAway','scenarioReturn','scenarioQuiet','scenarioQuietOff','scenarioCheck','scenarioLock','scenarioUpdate'])$(id).checked=false;toast('Сценарий сохранён')}catch(e){toast(e.message||'Не удалось сохранить сценарий')}finally{this.disabled=false}};
function renderMusic(status={}){const source=status.now_source||'pc_agent',raw=String(status.now_listening||'').trim(),stale=!raw||/нет (свежих )?данных|ничего не играет/i.test(raw);document.querySelectorAll('#sourceSeg button').forEach(b=>b.classList.toggle('on',b.dataset.source===source));$('homeSource').textContent=status.now_source_label||source;$('musicSourceLabel').textContent='Источник · '+(status.now_source_label||source);$('homeTrack').textContent=stale?'Нет свежих данных':raw;$('musicNow').textContent=stale?'Нет свежих данных':raw;$('homeTrackHint').textContent=stale?'Выберите ПК, iPhone или VK — поиск музыки всё равно доступен.':'Нажмите раздел «Музыка», чтобы открыть трек в сервисах.';$('musicEmptyHint').textContent=stale?'Источник пока не прислал трек. Введите название ниже или переключите источник.':'Можно найти этот трек во всех сервисах ниже.';$('musicInput').value=stale?'':raw;$('discordTag').value=status.discord_tag||'';$('vkState').textContent=status.vk_connected?'подключён':'не подключён'}
function renderWeather(text=''){const parts=String(text||'').split(',').map(x=>x.trim()).filter(Boolean),first=parts.shift()||'Погода обновляется…';let place='Погода',main=first;if(first.includes(':')){const cut=first.indexOf(':');place='Погода · '+first.slice(0,cut);main=first.slice(cut+1).trim()}$('weatherPlace').textContent=place;$('weatherMain').textContent=main;$('weatherDetails').textContent=parts.join(' · ')||'Свежая сводка появится после обновления сервера.'}
function renderInstaller(info={}){if(state.boot?.archive?.mode==='synology'){$('downloadInstallerBtn').textContent='Выбрать приложение';$('downloadInstallerBtn').disabled=false;$('installerMeta').textContent='XASS 0.22.0 · Бета';return}const ready=!!(info.available||info.fallback_url);$('downloadInstallerBtn').disabled=!ready;$('installerMeta').textContent=info.available?'Версия '+(info.version||'—')+' · '+(info.size?Math.max(1,Math.round(info.size/1048576))+' МБ':'готов к загрузке'):info.fallback_url?'Стабильный установщик доступен через GitHub':'Установщик ещё собирается'}
async function loadAgentCommandHistory(source,row){let panel=row.querySelector('.agent-command-history-panel');if(!panel){panel=document.createElement('div');panel.className='agent-command-history-panel full';row.querySelector('.row-main').appendChild(panel)}panel.innerHTML='<div class="row-sub">Загрузка истории…</div>';try{const [commandsResponse,stateResponse]=await Promise.all([api('agents/'+encodeURIComponent(source)+'/commands'),api('agents/'+encodeURIComponent(source)+'/history')]);if(!commandsResponse.data?.ok)throw new Error(commandsResponse.data?.detail||'История недоступна');const stateRows=(stateResponse.data?.history||[]).slice(0,12),stateHtml='<div class="eyebrow" style="margin-top:12px">История состояния</div>'+stateRows.map(item=>{const m=item.metrics||{};return'<div class="log"><div class="log-meta"><span>'+(item.is_online?'ONLINE':'OFFLINE')+' · v'+esc(item.agent_version)+'</span><span>'+new Date(item.created_at).toLocaleString('ru-RU')+'</span></div><div class="log-text">CPU '+valueText(m.cpu_percent,'%')+' · RAM '+valueText(m.ram_used_percent,'%')+' · диск '+valueText(m.disk_used_percent,'%')+(item.last_error?' · '+esc(item.last_error):'')+'</div></div>'}).join(''),commandHtml='<div class="eyebrow" style="margin-top:12px">Команды</div>'+((commandsResponse.data.commands||[]).map(item=>{const message=item.result?.message||'',time=item.not_before_at&&item.status==='pending'?'после '+new Date(item.not_before_at).toLocaleString('ru-RU'):new Date(item.created_at).toLocaleString('ru-RU');return'<div class="log"><div class="log-meta"><span>'+esc(item.command+' · '+item.status)+'</span><span>'+esc(time)+'</span></div><div class="log-text">'+esc(message||'Ожидает результата')+'</div>'+(item.can_cancel?'<button class="btn command-cancel" data-id="'+item.id+'" style="margin-top:7px">Отменить</button>':'')+'</div>'}).join('')||'<div class="row-sub">Команд ещё не было.</div>');panel.innerHTML=stateHtml+commandHtml;panel.querySelectorAll('.command-cancel').forEach(btn=>btn.onclick=()=>ask('Отменить команду до её доставки агенту?',async ok=>{if(!ok)return;const cancel=await api('agents/'+encodeURIComponent(source)+'/commands/'+btn.dataset.id,{method:'DELETE'});if(cancel.data?.ok){toast('Команда отменена');loadAgentCommandHistory(source,row)}else toast(cancel.data?.detail||'Команду уже нельзя отменить')}))}catch(e){panel.innerHTML='<div class="warning">'+esc(e.message)+'</div>'}}
function bindCommands(){const dangerous=new Set(['lock','sleep','reboot','shutdown','restart','update','cleanup_archive']),labels={lock:'Заблокировать экран',sleep:'Перевести ПК в сон',reboot:'Перезагрузить ПК',shutdown:'Выключить ПК',restart:'Перезапустить агент',update:'Установить обновление',cleanup_archive:'Удалить локальные медиа архива (тексты останутся)'};document.querySelectorAll('.agent-command').forEach(btn=>btn.onclick=()=>{const run=async()=>{btn.disabled=true;try{const command=btn.dataset.command,purpose='agent:'+command+':'+btn.dataset.source,proof=dangerous.has(command)?await passkeyAction(purpose):'',r=await api('agents/'+encodeURIComponent(btn.dataset.source)+'/commands',{method:'POST',body:{command,payload:{},action_proof:proof}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось отправить команду');toast(command==='lock'?'Команда Win + L отправлена':'Команда отправлена');await loadBoot()}catch(e){if(e?.name!=='NotAllowedError')toast(e.message||'Нет связи')}finally{btn.disabled=false}};dangerous.has(btn.dataset.command)?ask((labels[btn.dataset.command]||'Выполнить действие')+' на «'+btn.dataset.source+'»?',ok=>ok&&run()):run()});document.querySelectorAll('.archive-toggle').forEach(btn=>btn.onclick=async()=>{btn.disabled=true;try{const enabled=btn.dataset.enabled==='true',r=await api('agents/'+encodeURIComponent(btn.dataset.source)+'/archive',{method:'POST',body:{enabled}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось изменить хранилище');toast(enabled?'Агент выбран для локального архива':'Локальный архив на агенте выключен');await loadBoot()}catch(e){toast(e.message)}finally{btn.disabled=false}})}
function renderDomainReadiness(config={}){state.pwaConfig=config;const req=config.requirements||{bot_token:true,bot_username:!!config.bot_username,owner_user_id:true,https:location.protocol==='https:'},domain=config.domain||location.hostname;$('botFatherDomain').value=domain;document.querySelectorAll('[data-ready]').forEach(row=>{const ok=!!req[row.dataset.ready];row.classList.toggle('ok',ok);row.classList.toggle('bad',!ok);row.querySelector('.ready-icon').textContent=ok?'✓':'!'});const missing=Object.entries(req).filter(([,ok])=>!ok).map(([key])=>({bot_token:'BOT_TOKEN',bot_username:'имя бота',owner_user_id:'OWNER_USER_ID',https:'HTTPS'}[key]||key));$('domainNotice').textContent=missing.length?'Локально не готово: '+missing.join(', ')+'. Это не означает, что /setdomain не сохранён.':'Локальная часть XASS готова. Если Telegram ещё показывает ошибку, повторите /setdomain для того же бота и отправьте ровно «'+domain+'».'}
async function loadPwaReadiness(){try{const r=await pwaApi('config');if(r.data?.ok)renderDomainReadiness(r.data);else renderDomainReadiness({})}catch(e){renderDomainReadiness({})}}
function renderPasskeys(list=[]){$('passkeyList').innerHTML=list.map(x=>'<div class="security-item"><div class="security-info"><input class="input security-name" data-passkey-name="'+esc(x.id)+'" value="'+esc(x.name||'Passkey')+'" maxlength="120"><span>'+(x.last_used_at?'использован '+esc(age(x.last_used_at)):'добавлен '+esc(age(x.created_at)))+(x.backed_up?' · синхронизирован':'')+'</span></div><button class="btn security-rename" type="button" data-passkey="'+esc(x.id)+'">Сохранить имя</button><button class="btn danger security-delete" type="button" data-passkey="'+esc(x.id)+'" data-name="'+esc(x.name||'Passkey')+'">Удалить</button></div>').join('')||'<div class="empty">Passkey ещё не добавлен.</div>';document.querySelectorAll('.security-rename').forEach(button=>button.onclick=async()=>{const input=document.querySelector('[data-passkey-name="'+button.dataset.passkey+'"]'),r=await api('passkeys/'+button.dataset.passkey,{method:'PUT',body:{name:input.value.trim()}});if(r.data?.ok){toast('Название сохранено');loadBoot()}else toast(r.data?.detail||'Не удалось переименовать')});document.querySelectorAll('.security-delete').forEach(button=>button.onclick=()=>ask('Удалить «'+button.dataset.name+'»? Потерянное устройство больше не сможет входить в XASS.',ok=>ok&&deletePasskey(button.dataset.passkey)))}
async function deletePasskey(id){try{const purpose='passkey:delete:'+id,proof=await passkeyAction(purpose),r=await api('passkeys/'+encodeURIComponent(id),{method:'DELETE',headers:{'X-XASS-Action-Proof':proof}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось удалить Passkey');toast('Passkey удалён');await loadBoot()}catch(e){if(e?.name!=='NotAllowedError')toast(e.message||'Удаление отменено')}}
function renderActionAudit(list=[]){const labels={agent_command:'Команда агенту',agent_command_result:'Результат команды',agent_command_cancelled:'Отмена команды',server_update:'Обновление сервера',server_restart:'Перезапуск сервера',passkey_deleted:'Удаление Passkey',passkey_registered:'Регистрация Passkey',sessions_revoked:'Завершение сеансов',config_restored:'Восстановление настроек',scenario_run:'Запуск сценария',diagnostic_action:'Восстановление'};$('actionAuditList').innerHTML=(list||[]).map(x=>{const p=x.payload||{},detail=[p.source||p.channel,p.source_name,p.device,p.scenario_id,p.command,p.status||p.result,p.message,p.error,p.ip_prefix,p.operation_id?'ID '+String(p.operation_id).slice(0,12):''].filter(Boolean).join(' · ');return'<div class="log"><div class="log-meta"><span>'+esc(labels[x.action]||x.action)+' · user '+esc(x.actor_user_id||'—')+'</span><span>'+new Date(x.created_at).toLocaleString('ru-RU')+'</span></div><div class="log-text">'+esc(detail||'Выполнено')+'</div></div>'}).join('')||'<div class="empty">По этим фильтрам событий нет.</div>'}
async function loadAudit(){const params=new URLSearchParams({limit:'100'}),fields={device:'auditDevice',action:'auditAction',source:'auditSource',result:'auditResult',date_from:'auditFrom',date_to:'auditTo'};for(const [key,id] of Object.entries(fields)){const value=$(id).value;if(value)params.set(key,value)}const r=await api('audit?'+params);if(r.data?.ok)renderActionAudit(r.data.items||[]);else toast(r.data?.detail||'Не удалось загрузить журнал')}$('auditApply').onclick=loadAudit;
function renderArchiveSummary(data={}){window.XASSArchive?.summary(data)}
function renderBoot(data){state.boot=data;state.owner=!!data.user?.is_owner;const version=data.app_version||'';$('appVersion').textContent='XASS '+version;$('headVersion').textContent=version||'—';$('headStatus').textContent='В сети';$('headDot').className='dot ok';$('helloTitle').textContent=(data.user?.first_name?'Привет, '+data.user.first_name+'.':'Система в сети.');$('homeMetrics').innerHTML=metricHtml(data.metrics);$('serverMetrics').innerHTML=metricHtml(data.metrics);$('homeDevices').innerHTML=deviceHtml((data.sources||[]).slice(0,3));$('homeDevices').classList.add('soft');$('deviceList').innerHTML=deviceHtml(data.sources||[],true);bindCommands();renderSettings(data.settings);renderScenarios(data.scenarios||[]);renderMusic(data.status);renderWeather(data.status?.weather);renderInstaller(data.windows_installer||{});renderPasskeys(data.passkeys||[]);renderActionAudit(data.admin_actions||[]);renderArchiveSummary(data.archive||{});$('vkAppId').value=data.vk_app_id||'';$('pwaUrl').value=state.iosPairLink||'Создайте одноразовую ссылку для iPhone';$('botFatherDomain').value=location.hostname;$('homeOpenSite').href=location.origin+'/profile.php';$('serviceList').innerHTML=Object.entries(data.services||{}).map(([name,value])=>'<div class="row"><div class="row-main"><div class="row-title">'+esc(name)+'</div></div><span class="status '+(value==='active'?'':'off')+'">'+esc(value)+'</span></div>').join('')||'<div class="empty">Сервисы не настроены.</div>';$('gate').style.display='none';$('app').hidden=false;$('tabs').hidden=false;$('logoutBtn').style.display=state.pwa?'inline-block':'none';loadPwaReadiness();document.dispatchEvent(new CustomEvent('xass:boot',{detail:data}))}
function setHomeDevicesState(phase) {
  const list = $('homeDevices');
  const status = $('homeDevicesStatus');
  const hasDevices = Boolean(state.boot?.sources?.length);
  list.setAttribute('aria-busy', String(phase === 'loading'));
  $('homeDevicesRetry').hidden = phase !== 'error';
  if (phase === 'loading') {
    status.textContent = state.boot ? 'Обновляем список устройств…' : 'Загружаем список устройств…';
  } else if (phase === 'error') {
    list.hidden = true;
    status.textContent = 'Не удалось загрузить список устройств.';
  } else {
    list.hidden = !hasDevices;
    status.textContent = hasDevices ? '' : 'Устройств пока нет. Чтобы подключить первый ПК, откройте «Инструменты» → «Агенты».';
  }
}

let bootPromise = null;
function loadBoot() {
  if (bootPromise) return bootPromise;
  let accessDenied = false;
  if ($('app').hidden) {
    $('deny').style.display = 'none';
    $('login').style.display = 'none';
    $('loader').style.display = 'flex';
  }
  setHomeDevicesState('loading');
  bootPromise = api('bootstrap').then(async r => {
    accessDenied = r.status === 401 || r.status === 403;
    if (initData && !demo && accessDenied && window.XassInbox && await window.XassInbox.guest()) {
      $('gate').style.display = 'none';
      return;
    }
    if (r.status !== 200 || !r.data?.ok) throw new Error(r.data?.detail || 'Не удалось загрузить данные');
    renderBoot(r.data);
    renderDeviceList();
    renderSystemStatus(r.data.system_status || {});
    renderScenarioDevices();
    setHomeDevicesState('ready');
    $('logoutAllBtn').style.display = state.pwa ? 'inline-block' : 'none';
    if (!state.shortcutHandled) {
      state.shortcutHandled = true;
      const shortcut = new URLSearchParams(location.search).get('view') || location.hash.replace(/^#/, '');
      if (['inbox','inbox-settings'].includes(shortcut) && state.owner && !demo)
        window.XassInbox?.open(shortcut === 'inbox' ? 'archive' : 'settings');
      if (['tools', 'music', 'hermes', 'link', 'models'].includes(shortcut)) showView(shortcut);
      if (shortcut === 'archive') {
        showView('tools');
        loadConversations();
        requestAnimationFrame(() => $('conversationsRefresh').closest('.section').scrollIntoView());
      }
    }
  }).catch(error => {
    setHomeDevicesState('error');
    if (accessDenied) document.dispatchEvent(new Event('xass:logout'));
    if (!$('app').hidden) {
      $('headStatus').textContent = accessDenied ? 'Нет доступа' : 'Нет связи с сервером';
      $('headDot').className = 'dot bad';
      toast(error.message || 'Не удалось обновить данные');
    } else if (accessDenied) {
      showDeny(error.message);
    } else {
      showDeny('Проверьте соединение и повторите попытку.', 'Не удалось загрузить главную');
    }
  }).finally(() => { bootPromise = null; });
  return bootPromise;
}
$('homeDevicesRetry').onclick = loadBoot;
function showDeny(text, title = 'Нет доступа') {
  $('denyTitle').textContent = title;
  $('loader').style.display = 'none';
  $('login').style.display = 'none';
  $('deny').style.display = 'block';
  $('denyText').textContent = text || 'Не удалось подключиться.';
}
function showView(name){document.querySelectorAll('.view').forEach(v=>v.classList.toggle('on',v.id==='view-'+name));document.querySelectorAll('.tab').forEach(t=>t.classList.toggle('on',t.dataset.view===name));scrollTo({top:0,behavior:'smooth'});if(name==='site'&&!state.site)loadSite();if(name==='tools'){loadUpdateStatus();loadNotifications()}document.dispatchEvent(new CustomEvent('xass:view',{detail:{name}}))}
document.querySelectorAll('[data-view]').forEach(button=>button.onclick=()=>{const leavingSite=document.getElementById('view-site').classList.contains('on')&&button.dataset.view!=='site'&&state.profileDirty;if(leavingSite)return ask('Есть несохранённые изменения профиля. Перейти без сохранения?',ok=>ok&&showView(button.dataset.view));showView(button.dataset.view)});$('retryBtn').onclick=()=>location.reload();$('refreshBtn').onclick=loadBoot;
function showIosPairLink(data={}){state.iosPairLink=data.link||'';if(data.public_url){$('pwaPublicUrl').value=data.public_url;if(state.boot?.settings)state.boot.settings.service_base_url=data.public_url}$('iosPairLink').value=state.iosPairLink;$('pwaUrl').value=state.iosPairLink||'Создайте одноразовую ссылку для iPhone';$('iosPairExpiry').textContent=state.iosPairLink?'Ссылка действует '+(data.ttl_minutes||10)+' минут и сработает один раз.':'';$('iosPairPanel').classList.toggle('show',!!state.iosPairLink)}
async function createIosPairLink(){const button=$('createIosLinkBtn'),publicUrl=$('pwaPublicUrl').value.trim();if(!publicUrl)return toast('Укажите публичный HTTPS‑адрес XASS');button.disabled=true;button.textContent='Создаю защищённую ссылку…';try{const r=await api('pwa/pair-link',{method:'POST',body:{public_url:publicUrl}});if(r.status!==200||!r.data?.ok)throw new Error(r.data?.detail||'Не удалось создать ссылку');showIosPairLink(r.data);toast(r.data.menu_update_scheduled?'Ссылка готова · кнопка бота обновится в фоне':'Ссылка для iPhone готова');haptic('medium');return r.data.link}catch(e){toast(e.message||'Не удалось создать ссылку');return''}finally{button.disabled=false;button.textContent='Создать новую ссылку для iPhone'}}
$('createIosLinkBtn').onclick=createIosPairLink;
$('copyIosPairLinkBtn').onclick=()=>state.iosPairLink&&copyText(state.iosPairLink).then(()=>toast('Одноразовая ссылка скопирована'));
$('shareIosPairLinkBtn').onclick=async()=>{const url=state.iosPairLink;if(!url)return;if(tg?.openLink){tg.openLink(url);return}if(navigator.share){try{await navigator.share({title:'XASS',text:'Одноразовый вход XASS на iPhone',url});return}catch(e){if(e?.name==='AbortError')return}}window.open(url,'_blank','noopener')};
$('copyPwaLinkBtn').onclick=async()=>{const url=state.iosPairLink||await createIosPairLink();if(url)await copyText(url).then(()=>toast('Ссылка XASS скопирована'))};
$('sharePwaBtn').onclick=async()=>{const url=state.iosPairLink||await createIosPairLink();if(!url)return;if(navigator.share){try{await navigator.share({title:'XASS',text:'Открыть XASS и добавить на экран Домой',url});return}catch(e){if(e?.name==='AbortError')return}}if(tg?.openLink)tg.openLink(url);else window.open(url,'_blank','noopener')};
$('homeOpenSite').onclick=event=>{if(!tg?.openLink)return;event.preventDefault();tg.openLink($('homeOpenSite').href)};
$('copyDomainBtn').onclick=()=>copyText(location.hostname).then(()=>toast('Домен скопирован'));
$('openBotFatherBtn').onclick=()=>{const url='https://t.me/BotFather';if(tg?.openTelegramLink)tg.openTelegramLink(url);else window.open(url,'_blank')};
function pushSetting(key,value,done){api('setting',{method:'POST',body:{key,value}}).then(r=>{if(!r.data?.ok)return toast(r.data?.detail||'Ошибка');if(r.data.settings){state.boot.settings=r.data.settings;renderSettings(r.data.settings)}if(r.data.status){state.boot.status=r.data.status;renderMusic(r.data.status)}done?.()})}
$('saveModeBtn').onclick=()=>pushSetting('save_mode_cycle',null);$('quietToggle').onclick=()=>pushSetting('quiet_toggle',null);$('awayToggle').onclick=()=>pushSetting('away_toggle',null);
$('quickLockAll')?.addEventListener('click', ()=>{
  const pcs = (state.boot?.sources || []).filter(isPc).filter(x => x.is_online);
  if(!pcs.length) return toast('Нет активных ПК онлайн для блокировки');
  ask('Заблокировать экран на всех активных ПК (' + pcs.length + ' шт.)?', async ok => {
    if(!ok) return;
    haptic('heavy');
    for(const agent of pcs){
      try{
        const proof = await passkeyAction('agent:lock:' + agent.source_name);
        await api('agents/' + encodeURIComponent(agent.source_name) + '/commands', {
          method: 'POST', body: { command: 'lock', payload: {}, action_proof: proof }
        });
      }catch(e){if(e?.name !== 'NotAllowedError') toast(e.message || 'Ошибка блокировки');}
    }
    toast('Команда блокировки отправлена на ПК');
    await loadBoot();
  });
});
$('quickAway')?.addEventListener('click', ()=>{
  haptic('medium');
  pushSetting('away_toggle', null, ()=>{
    const isAway = state.boot?.settings?.away_enabled;
    toast(isAway ? 'Режим «Не в сети» включён' : 'Режим «Не в сети» выключен');
    if($('quickAwayLabel')) $('quickAwayLabel').textContent = isAway ? 'В сети' : 'Не в сети';
  });
});
$('quickCheckPC')?.addEventListener('click', async ()=>{
  haptic('light');
  toast('Проверяю состояние ПК…');
  await loadBoot();
  toast('Состояние обновлено');
});
$('quickOpenMusic')?.addEventListener('click', ()=>{
  haptic('light');
  showView('music');
});$('awaySaveBtn').onclick=()=>pushSetting('away_message',$('awayMessage').value,()=>toast('Автоответ сохранён'));function updateAwayCount(){$('awayCount').textContent=$('awayMessage').value.length+' / 4000'}$('awayMessage').addEventListener('input',updateAwayCount);
document.querySelectorAll('#sourceSeg button').forEach(button=>button.onclick=()=>pushSetting('now_source',button.dataset.source,()=>{renderMusic({...state.boot.status,now_source:button.dataset.source,now_source_label:button.textContent});toast('Источник изменён')}));
async function findMusic(){const q=$('musicInput').value.trim();if(!q)return toast('Введите исполнителя и трек');$('musicBtn').disabled=true;$('musicBtn').textContent='Ищу…';try{const r=await api('music?q='+encodeURIComponent(q));if(!r.data?.ok)throw new Error(r.data?.detail||'Не найдено');const d=r.data;$('musicResult').style.display='block';$('musicTitle').textContent=[d.artist,d.title].filter(Boolean).join(' — ')||d.query;$('musicMeta').textContent=d.album||'Альбом не указан';$('musicArt').src=d.artwork_url||'/assets/xass-app-icon-192.png';$('musicLinks').innerHTML=Object.entries(d.links||{}).map(([label,url])=>'<a href="'+esc(url)+'" target="_blank" rel="noopener">'+esc(label)+' ↗</a>').join('');haptic('medium')}catch(e){toast(e.message)}finally{$('musicBtn').disabled=false;$('musicBtn').textContent='Найти'}}$('musicBtn').onclick=findMusic;$('musicInput').addEventListener('keydown',e=>{if(e.key==='Enter')findMusic()});
$('discordSave').onclick=()=>pushSetting('discord_tag',$('discordTag').value,()=>toast('Discord сохранён'));$('vkSave').onclick=()=>pushSetting('vk_app_id',$('vkAppId').value,()=>toast('VK App ID сохранён'));$('vkConnect').onclick=()=>api('vk-url?chat_id='+(state.boot?.user?.id||'')).then(r=>{if(!r.data?.ok)return toast(r.data?.detail||'Сначала сохраните VK App ID');const url=r.data.url;if(tg?.openLink)tg.openLink(url);else window.open(url,'_blank')});
// The file, clipboard and QR refer to the same one-use Windows profile.
let pairEpoch=0,pairTimer;
function clearPcPair(){
  pairEpoch++;
  clearTimeout(pairTimer);
  state.connection=null;
  $('pairPanel').style.display='none';
  $('pairCode').textContent='';
  $('pairServerUrl').value='';
  $('pairExpiry').textContent='';
  const image=$('pairQr');
  image.classList.remove('ready');
  image.removeAttribute('src');
  if(image.dataset.url)URL.revokeObjectURL(image.dataset.url);
  delete image.dataset.url;
}
function checkedPcProfile(data,key){
  const p=data?.connection, pub=p?.e2e_public_jwk;
  if(!p||p.format!=='xass-connect'||p.version!==1||p.server_url!==location.origin||
     !/^[A-Z2-9-]{4,64}$/.test(p.pair_code)||data.code!==p.pair_code||
     !pub||pub.kty!=='EC'||pub.crv!=='P-256'||!pub.x||!pub.y||pub.x!==key.x||pub.y!==key.y||
     !(Date.parse(p.expires_at)>Date.now()))return null;
  return {format:'xass-connect',version:1,server_url:p.server_url,pair_code:p.pair_code,
    expires_at:p.expires_at,source_name:p.source_name||'',auto_update:p.auto_update!==false,
    e2e_public_jwk:{kty:'EC',crv:'P-256',x:pub.x,y:pub.y}};
}
function connection(){
  const p=state.connection;
  if(!p||Date.parse(p.expires_at)<=Date.now()){
    clearPcPair();
    toast('Срок действия кода истёк. Нажмите «Добавить ПК» ещё раз.');
    return null;
  }
  return p;
}
function expirePcPair(){
  if(!state.connection)return;
  const left=Date.parse(state.connection.expires_at)-Date.now();
  if(left<=0){clearPcPair();return;}
  clearTimeout(pairTimer);
  pairTimer=setTimeout(expirePcPair,Math.min(left,2147483647));
}
document.addEventListener('xass:logout',clearPcPair);
window.addEventListener('pagehide',clearPcPair);
document.addEventListener('visibilitychange',expirePcPair);
$('monitorPair').addEventListener('click',clearPcPair);
$('pairBtn').onclick=async function(){
  if(this.disabled||$('monitorPair').disabled)return;
  clearPcPair();
  const ticket=pairEpoch;
  this.disabled=$('monitorPair').disabled=true;
  try{
    if(demo)return toast('Код доступен только в личном XASS.');
    const {publicJwk}=await XassE2E.ensureOwnerKeys();
    if(ticket!==pairEpoch)return;
    const r=await api('agents/pair-code',{method:'POST',body:{server_url:location.origin,e2e_public_jwk:publicJwk}});
    if(ticket!==pairEpoch)return;
    if(!r.data?.ok)return toast(typeof r.data?.detail==='string'?r.data.detail:'Не удалось получить код. Откройте XASS заново.');
    const p=checkedPcProfile(r.data,publicJwk);
    if(!p)return toast('Профиль не подтверждён. Проверьте время устройства и адрес XASS.');
    state.connection=p;
    $('pairCode').textContent=p.pair_code;
    $('pairServerUrl').value=p.server_url;
    $('pairExpiry').textContent='Одно подключение до '+new Date(p.expires_at).toLocaleTimeString('ru-RU')+
      '. На ПК: Настройки → Подключение → Вставить JSON. Не передавайте код другим людям.';
    $('pairPanel').style.display='block';
    expirePcPair();
    if(r.data.qr_svg){
      const url=URL.createObjectURL(new Blob([r.data.qr_svg],{type:'image/svg+xml'}));
      const image=$('pairQr');
      image.src=url;image.dataset.url=url;image.classList.add('ready');
    }
  }catch{if(ticket===pairEpoch)toast('Не удалось создать защищённый профиль. Проверьте подключение и доступ к хранилищу браузера.');}
  finally{this.disabled=$('monitorPair').disabled=false;}
};
$('downloadPairBtn').onclick=()=>{
  const p=connection();
  if(!p)return;
  const url=URL.createObjectURL(new Blob([JSON.stringify(p,null,2)],{type:'application/json'}));
  const a=document.createElement('a');a.href=url;a.download='xass-connect.xass';a.click();
  setTimeout(()=>URL.revokeObjectURL(url),2000);
};
async function copyPcPair(codeOnly){
  const p=connection();
  if(!p)return;
  try {
    const ok=await copyText(codeOnly?p.pair_code:JSON.stringify(p));
    if(ok===false)throw Error();
    toast(codeOnly?'Код скопирован':'Профиль скопирован. На ПК нажмите «Вставить JSON».');
  } catch {toast('Браузер запретил копирование. Скачайте файл .xass или введите код вручную.');}
}
$('copyPairBtn').onclick=()=>copyPcPair(false);
$('copyPcCodeBtn').onclick=()=>copyPcPair(true);
$('downloadInstallerBtn').onclick=async function(){if(state.boot?.archive?.mode==='synology'){showView('home');$('xassApps').open=true;requestAnimationFrame(()=>$('xassApps').scrollIntoView({block:'start'}));return}if(demo)return toast('Демо: загрузка XASS-Setup.exe');this.disabled=true;const fallback=state.boot?.windows_installer?.fallback_url||'';try{const result=await api('agent-installer/ticket');if(!result.data?.ok)throw new Error(result.data?.detail||'Локальный установщик недоступен');const streamUrl='/proxy.php?_binary=1&_p='+encodeURIComponent(result.data.download_path),a=document.createElement('a');a.href=streamUrl;a.download=state.boot?.windows_installer?.file_name||'XASS-Setup.exe';document.body.appendChild(a);a.click();a.remove();toast('Загрузка установщика началась')}catch(e){if(fallback){if(tg?.openLink)tg.openLink(fallback);else window.open(fallback,'_blank');toast('Открываю резервную загрузку GitHub')}else toast(e.message||'Не удалось скачать установщик')}finally{setTimeout(()=>renderInstaller(state.boot.windows_installer||{}),700)}};
async function loadUpdateStatus(){
  if (state.boot?.archive?.mode==='synology') return;
  const button=$('runUpdateBtn'),check=$('checkUpdateBtn'),output=$('updateResult');
  button.disabled=true;check.disabled=true;output.style.display='block';output.textContent='Проверяю обновления…';
  try{
    const r=await api('update-status'),d=r.data||{};
    if(r.status!==200||!d.ok)throw new Error(d.detail||'Сервер не ответил на проверку');
    if(d.managed_by) {
      output.textContent='XASS '+d.version+' · Обновления сервера устанавливаются в '+d.managed_by+'.';
      button.hidden=true;
      return;
    }
    if(d.errors?.length)throw new Error(d.errors.join('\n'));
    const current=d.current?.short_hash||'не определён',remote=d.remote?.short_hash||'не определён';
    output.textContent=(d.has_updates?'Сервер: доступно изменений: '+(d.commits||[]).length:'Сервер: новых обновлений нет')+'\nВетка: '+(d.branch||'не определена')+' · установлен '+current+' · origin '+remote+'\nЭто проверка серверного кода. Windows-приложение обновляется отдельно в разделе «Обновления» на ПК.';
    button.disabled=!d.has_updates;
  }catch(error){output.textContent='Не удалось проверить обновление: '+(error.message||'нет связи')}
  finally{check.disabled=false}
}
$('checkUpdateBtn').onclick=loadUpdateStatus;async function runServerUpdate(){const button=$('runUpdateBtn');button.disabled=true;$('updateResult').style.display='block';$('updateResult').textContent='Подтверждаю и устанавливаю обновление…';try{const proof=await passkeyAction('server:update'),r=await api('run-update',{method:'POST',headers:{'X-XASS-Action-Proof':proof}});if(!r.data?.ok)throw new Error(r.data?.error||r.data?.detail||'Обновление не выполнено');$('updateResult').textContent='Готово\n'+(r.data.steps||[]).join('\n')}catch(e){$('updateResult').textContent='Ошибка: '+(e.message||'нет связи')}finally{button.disabled=false}}$('runUpdateBtn').onclick=()=>ask('Установить обновление сервера? XASS перезапустит только нужный сервис.',ok=>ok&&runServerUpdate());$('restartServerBtn').onclick=()=>ask('Перезапустить backend XASS?',async ok=>{if(!ok)return;try{const proof=await passkeyAction('server:restart'),r=await api('restart',{method:'POST',headers:{'X-XASS-Action-Proof':proof}});if(!r.data?.ok)throw new Error(r.data?.detail||'Перезапуск не запланирован');toast('Перезапуск запланирован')}catch(e){toast(e.message||'Не удалось перезапустить сервер')}});
function loadLogs(){api('logs?limit=30').then(r=>{$('logList').innerHTML=(r.data?.logs||[]).map(x=>'<div class="log"><div class="log-meta"><span>'+esc(x.chat_title||x.from_username||'XASS')+' · '+esc(x.direction||'')+'</span><span>'+(x.date?new Date(x.date).toLocaleString('ru-RU'):'')+'</span></div><div class="log-text">'+esc(x.text||'')+'</div></div>').join('')||'<div class="empty">Сообщений нет.</div>'})}$('logsBtn').onclick=loadLogs;
function loadConversations(){return window.XASSArchive?.refresh()}
function passkeyErrorMessage(error){
  if(error?.name==='NotAllowedError')return 'Проверка отменена или время истекло. Нажмите ещё раз.';
  if(error?.name==='InvalidStateError')return 'Этот ключ уже добавлен. Используйте его для входа или выберите другое устройство.';
  if(error?.name==='SecurityError')return 'Откройте XASS по тому же HTTPS-адресу в Safari, Chrome или Edge.';
  return error?.message||'Не удалось проверить ключ. Повторите попытку.';
}
async function registerPasskey(){
  if(!window.isSecureContext||!window.PublicKeyCredential||!navigator.credentials?.create)return toast('Откройте XASS в Safari, Chrome или Edge по HTTPS, чтобы добавить ключ.');
  const button=$('registerPasskeyBtn');button.disabled=true;
  try{
    const start=await pwaApi('passkeys/register/options',{method:'POST'});
    if(start.status!==200||!start.data?.ok)throw new Error(start.data?.detail||'Не удалось начать добавление ключа');
    const credential=await navigator.credentials.create({publicKey:prepareCredentialOptions(start.data.options)});
    if(!credential)throw new Error('Создание ключа отменено. Нажмите ещё раз.');
    const automaticName=/iPhone|iPad/i.test(navigator.userAgent)?'Face ID на iPhone':/Windows/i.test(navigator.userAgent)?'Windows Hello':'Passkey устройства';
    const name=$('passkeyDeviceName').value.trim()||automaticName;
    const done=await pwaApi('passkeys/register/verify',{method:'POST',body:{transaction:start.data.transaction,credential:serializeCredential(credential),name}});
    if(done.status!==200||!done.data?.ok)throw new Error(done.data?.detail||'Не удалось сохранить Passkey');
    $('passkeyDeviceName').value='';toast('Face ID / Passkey добавлен');await loadBoot();
  }catch(error){toast(passkeyErrorMessage(error))}
  finally{button.disabled=false}
}
$('registerPasskeyBtn').onclick=registerPasskey;
function openQuoteEditor(row,item){row.innerHTML='<div class="quote-edit"><input class="input" value="'+esc(item.text)+'" maxlength="2000"><div class="toolbar" style="margin-top:8px"><button class="btn primary quote-save">Сохранить</button><button class="btn quote-cancel">Отмена</button></div></div>';const input=row.querySelector('input');input.focus();input.setSelectionRange(input.value.length,input.value.length);row.querySelector('.quote-cancel').onclick=loadQuotes;row.querySelector('.quote-save').onclick=async()=>{const text=input.value.trim();if(!text)return toast('Цитата не может быть пустой');const r=await api('quotes/'+encodeURIComponent(item.id),{method:'PUT',body:{text}});if(r.data?.ok){toast('Цитата обновлена');loadQuotes()}else toast(r.data?.detail||'Не удалось сохранить')}}
function renderQuotes(list=[]){$('quotesCount').textContent=list.length+' шт.';$('quoteList').innerHTML=list.map((x,index)=>'<div class="quote" data-id="'+esc(x.id)+'"><div class="quote-text">'+esc(x.text)+'</div><div class="quote-actions"><button class="btn quote-move" data-direction="up" type="button" aria-label="Поднять цитату" '+(index===0?'disabled':'')+'>↑</button><button class="btn quote-move" data-direction="down" type="button" aria-label="Опустить цитату" '+(index===list.length-1?'disabled':'')+'>↓</button><button class="btn quote-edit-btn" type="button">Изменить</button><button class="btn danger quote-delete" type="button">Удалить</button></div></div>').join('')||'<div class="empty">Цитат пока нет. Добавьте первую — она сразу появится на сайте.</div>';if(list[0])$('siteQuote').value=list[0].text;document.querySelectorAll('#quoteList .quote').forEach((row,index)=>{const item=list[index];row.querySelector('.quote-edit-btn').onclick=()=>openQuoteEditor(row,item);row.querySelectorAll('.quote-move').forEach(button=>button.onclick=async()=>{button.disabled=true;try{const r=await api('quotes/'+encodeURIComponent(item.id)+'/move',{method:'POST',body:{direction:button.dataset.direction}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось изменить порядок');renderQuotes(r.data.quotes||[])}catch(e){button.disabled=false;toast(e.message)}});row.querySelector('.quote-delete').onclick=()=>ask('Удалить эту цитату?',ok=>ok&&api('quotes/'+encodeURIComponent(item.id),{method:'DELETE'}).then(r=>{if(r.data?.ok){toast('Цитата удалена');renderQuotes(r.data.quotes||[])}else toast(r.data?.detail||'Ошибка')}))})}
function loadQuotes(){return api('quotes').then(r=>renderQuotes(r.data?.quotes||[]))}
$('quoteAdd').onclick=()=>{const text=$('quoteInput').value.trim();if(!text)return toast('Введите текст цитаты');api('quotes',{method:'POST',body:{text}}).then(r=>{if(r.data?.ok){$('quoteInput').value='';renderQuotes(r.data.quotes||[]);toast('Цитата добавлена');haptic('light')}else toast(r.data?.detail||'Ошибка')})};$('quoteInput').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();$('quoteAdd').click()}});$('copyDiag').onclick=()=>{const b=state.boot||{},safe={app_version:b.app_version,status:b.status,sources:(b.sources||[]).map(x=>({source_name:x.source_name,source_type:x.source_type,is_online:x.is_online,last_seen_at:x.last_seen_at,agent_version:x.agent_version})),metrics:b.metrics,services:b.services};copyText(JSON.stringify(safe,null,2)).then(()=>toast('Диагностика скопирована'))};
$('configExportBtn').onclick=async()=>{const passphrase=$('configPassword').value;if(passphrase.length<8)return toast('Введите пароль не короче 8 символов');$('configExportBtn').disabled=true;try{const r=await api('config/export-encrypted',{method:'POST',body:{passphrase}});if(r.data?.format!=='xass-config-encrypted')throw new Error(r.data?.detail||'Не удалось зашифровать резервную копию');const url=URL.createObjectURL(new Blob([JSON.stringify(r.data,null,2)],{type:'application/json'})),a=document.createElement('a');a.href=url;a.download='xass-backup-'+new Date().toISOString().slice(0,10)+'.xass-backup';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);toast('Зашифрованная резервная копия готова')}catch(e){toast(e.message||'Ошибка экспорта')}finally{$('configExportBtn').disabled=false}};$('configImportBtn').onclick=()=>$('configImportFile').click();$('configImportFile').accept='.xass-backup,application/json,.json';$('configImportFile').onchange=async event=>{const file=event.target.files?.[0];event.target.value='';if(!file)return;const passphrase=$('configPassword').value;if(passphrase.length<8)return toast('Введите пароль от резервной копии');let bundle;try{bundle=JSON.parse(await file.text());if(bundle?.format!=='xass-config-encrypted'||Number(bundle?.version)!==1)throw new Error('Нужна зашифрованная резервная копия .xass-backup')}catch(e){return toast(e.message||'Файл повреждён')}try{const preview=await api('config/preview',{method:'POST',body:{passphrase,bundle}});if(!preview.data?.ok)throw new Error(preview.data?.detail||'Не удалось проверить копию');const p=preview.data.preview||{};$('configPreview').textContent='Будет заменено: профиль, проекты '+p.projects.incoming+', цитаты '+p.quotes.incoming+', сценарии '+p.scenarios.incoming+', автоматизации '+(p.rules?.incoming||0)+', правила уведомлений '+p.notification_rules+'. Текущие секреты останутся на сервере.';ask('Проверка завершена. Восстановить «'+file.name+'»? Перед заменой XASS сохранит текущие данные.',async ok=>{if(!ok)return;try{const proof=await passkeyAction('config:restore'),r=await api('config/restore-encrypted',{method:'POST',headers:{'X-XASS-Action-Proof':proof},body:{passphrase,bundle}});if(!r.data?.ok)throw new Error(r.data?.detail||'Восстановление не выполнено');toast('Настройки восстановлены');await Promise.all([loadBoot(),loadSite(),loadQuotes()])}catch(e){toast(e.message||'Ошибка восстановления')}})}catch(e){$('configPreview').textContent='';toast(e.message||'Неверный пароль или файл повреждён')}};
function setAvatarPreview(url){const value=url||'/assets/xass-app-icon-192.png';$('siteAvatarPreview').src=value;$('siteAvatarEditPreview').src=value}
function updateProfilePreview(){const name=$('siteName').value.trim()||'XASS',title=$('siteTitle').value.trim()||'Публичный профиль';$('sitePreviewName').textContent=name;$('sitePreviewTitle').textContent=title;$('stackCount').textContent=$('siteStack').value.split(',').map(x=>x.trim()).filter(Boolean).length+' шт.';$('linksCount').textContent=$('siteLinks').value.split('\n').map(x=>x.trim()).filter(Boolean).length+' шт.'}
function setProfileDirty(dirty){state.profileDirty=dirty;$('profileSaveState').textContent=dirty?'Есть изменения':'Сохранено';$('profileSaveState').classList.toggle('changed',dirty);$('saveDockText').textContent=dirty?'Изменения ещё не сохранены':'Все изменения сохранены';try{dirty?tg?.enableClosingConfirmation?.():tg?.disableClosingConfirmation?.()}catch(e){}}
function markProfileDirty(){setProfileDirty(true);updateProfilePreview()}
const PROFILE_DRAFT_KEY='xass-profile-draft-v1';function readProfileDraft(){try{return JSON.parse(localStorage.getItem(PROFILE_DRAFT_KEY)||'null')}catch(e){return null}}function applyProfileDraft(draft){const p=draft?.profile||{},c=draft?.site_config||{};for(const [id,key] of [['siteName','name'],['siteUsername','username'],['siteTitle','title'],['siteBio','bio'],['siteTelegram','telegram_url'],['siteAvatar','avatar_url'],['siteQuote','quote']])if(key in p)$(id).value=p[key]||'';$('siteStack').value=(p.stack||[]).join(', ');$('siteLinks').value=(p.links||[]).map(x=>(x.label||'')+' | '+(x.url||'')).join('\n');if(/^#[0-9a-f]{6}$/i.test(c.accent_color||''))$('siteAccent').value=c.accent_color;const widgets=new Set(c.widgets||[]);document.querySelectorAll('[data-site-widget]').forEach(input=>input.checked=widgets.has(input.dataset.siteWidget));setAvatarPreview($('siteAvatar').value);markProfileDirty();toast('Черновик восстановлен')}
function renderSite(data){state.site=data;$('publicationBar').hidden=!data.publication_available;const p=data.profile||{},c=data.site_config||{},widgets=new Set(c.widgets||['about','quotes','music','weather','projects','contacts']);for(const [id,key] of [['siteName','name'],['siteUsername','username'],['siteTitle','title'],['siteBio','bio'],['siteTelegram','telegram_url'],['siteAvatar','avatar_url'],['siteQuote','quote']])$(id).value=p[key]||'';setAvatarPreview(p.avatar_url);$('siteStack').value=(p.stack||[]).join(', ');$('siteLinks').value=(p.links||[]).map(x=>(x.label||'')+' | '+(x.url||'')).join('\n');$('siteAccent').value=/^#[0-9a-f]{6}$/i.test(c.accent_color||'')?c.accent_color:'#376dff';document.querySelectorAll('[data-site-widget]').forEach(input=>input.checked=widgets.has(input.dataset.siteWidget));updateProfilePreview();setProfileDirty(false);renderProjects(data.projects||[]);loadQuotes();const url=data.public_url||location.origin+'/profile.php';$('homeOpenSite').href=url}
function loadSite(){api('site').then(r=>{if(!r.data?.ok)return toast(r.data?.detail||'Ошибка сайта');renderSite(r.data);if(state.draftPrompted)return;state.draftPrompted=true;const draft=readProfileDraft();if(draft?.profile)ask('На этом устройстве найден черновик профиля. Восстановить его?',ok=>ok&&applyProfileDraft(draft))})}
function profilePayload(){return{name:$('siteName').value,username:$('siteUsername').value,title:$('siteTitle').value,bio:$('siteBio').value,telegram_url:$('siteTelegram').value,avatar_url:$('siteAvatar').value,quote:$('siteQuote').value,stack:$('siteStack').value.split(',').map(x=>x.trim()).filter(Boolean),links:$('siteLinks').value.split('\n').map(line=>{const parts=line.split('|');return{label:(parts.shift()||'').trim(),url:parts.join('|').trim()}}).filter(x=>x.label&&x.url)}}
function siteConfigPayload(){return{accent_color:$('siteAccent').value,widgets:[...document.querySelectorAll('[data-site-widget]:checked')].map(input=>input.dataset.siteWidget)}}
$('saveProfileBtn').onclick=async function(){this.disabled=true;this.textContent='Сохраняю…';try{const [profileResult,configResult]=await Promise.all([api('site/profile',{method:'POST',body:profilePayload()}),api('site/config',{method:'POST',body:siteConfigPayload()})]);if(!profileResult.data?.ok)throw new Error(profileResult.data?.detail||'Профиль не сохранён');if(!configResult.data?.ok)throw new Error(configResult.data?.detail||'Стиль не сохранён');state.site={...state.site,profile:profileResult.data.profile,site_config:configResult.data.site_config};localStorage.removeItem(PROFILE_DRAFT_KEY);setProfileDirty(false);updateProfilePreview();toast('Изменения опубликованы');haptic('medium')}catch(e){toast(e.message||'Не удалось сохранить изменения')}finally{this.disabled=false;this.textContent='Сохранить изменения'}};$('saveProfileDraftBtn').onclick=()=>{try{localStorage.setItem(PROFILE_DRAFT_KEY,JSON.stringify({saved_at:new Date().toISOString(),profile:profilePayload(),site_config:siteConfigPayload()}));toast('Черновик сохранён только на этом устройстве')}catch(e){toast('Не удалось сохранить черновик')}};$('discardProfileBtn').onclick=()=>{if(!state.profileDirty)return toast('Несохранённых изменений нет');ask('Отменить несохранённые изменения профиля?',ok=>{if(!ok)return;localStorage.removeItem(PROFILE_DRAFT_KEY);renderSite(state.site);toast('Изменения отменены')})};$('openSiteBtn').onclick=()=>{const url=state.site?.public_url||location.origin+'/profile.php';tg?.openLink?tg.openLink(url):window.open(url,'_blank')};
['siteName','siteUsername','siteTitle','siteBio','siteTelegram','siteAvatar','siteStack','siteLinks','siteAccent'].forEach(id=>$(id).addEventListener('input',markProfileDirty));document.querySelectorAll('[data-site-widget]').forEach(input=>input.addEventListener('change',markProfileDirty));
$('siteAvatar').addEventListener('input',()=>setAvatarPreview($('siteAvatar').value.trim()));$('chooseAvatarBtn').onclick=()=>$('siteAvatarFile').click();$('clearAvatarBtn').onclick=()=>{$('siteAvatar').value='';setAvatarPreview('');markProfileDirty()};
function drawAvatarCrop(){const image=state.cropImage;if(!image)return;const canvas=$('avatarCropCanvas'),ctx=canvas.getContext('2d'),zoom=Number($('cropZoom').value)||1,base=Math.max(canvas.width/image.naturalWidth,canvas.height/image.naturalHeight),width=image.naturalWidth*base*zoom,height=image.naturalHeight*base*zoom,maxX=Math.max(0,(width-canvas.width)/2),maxY=Math.max(0,(height-canvas.height)/2),x=(canvas.width-width)/2+(Number($('cropX').value)||0)/100*maxX,y=(canvas.height-height)/2+(Number($('cropY').value)||0)/100*maxY;ctx.clearRect(0,0,canvas.width,canvas.height);ctx.drawImage(image,x,y,width,height)}
function closeAvatarCrop(){if(state.cropUrl)URL.revokeObjectURL(state.cropUrl);state.cropUrl='';state.cropImage=null;$('cropScreen').classList.remove('show');$('siteAvatarFile').value=''}
async function uploadCroppedAvatar(blob){$('chooseAvatarBtn').disabled=true;$('chooseAvatarBtn').textContent='Загружаю…';try{if(demo){$('siteAvatar').value='demo-avatar';setAvatarPreview(URL.createObjectURL(blob));toast('Демо: аватар кадрирован');return}const headers={'Content-Type':'image/jpeg'};if(initData)headers['X-Telegram-Init-Data']=initData;const response=await fetch('/proxy.php?_passthrough=1&_p='+encodeURIComponent('/api/mini/site/avatar'),{method:'POST',headers,body:blob,credentials:'include'}),data=await response.json();if(!response.ok||!data?.ok)throw new Error(data?.detail||'Ошибка загрузки');$('siteAvatar').value=data.avatar_url;setAvatarPreview(data.avatar_url);if(state.site)state.site.profile=data.profile;toast('Аватар обрезан и опубликован');haptic('medium')}catch(e){setAvatarPreview(state.site?.profile?.avatar_url||'');toast(e.message||'Не удалось загрузить аватар')}finally{$('chooseAvatarBtn').disabled=false;$('chooseAvatarBtn').textContent='Выбрать из галереи'}}
$('siteAvatarFile').addEventListener('change',()=>{const file=$('siteAvatarFile').files?.[0];if(!file)return;if(file.size>8*1024*1024){$('siteAvatarFile').value='';return toast('Файл больше 8 МБ')}if(!/^image\/(jpeg|png|webp)$/i.test(file.type)){ $('siteAvatarFile').value='';return toast('Нужен JPG, PNG или WebP')}state.cropUrl=URL.createObjectURL(file);const image=new Image();image.onload=()=>{state.cropImage=image;for(const id of ['cropZoom','cropX','cropY'])$(id).value=id==='cropZoom'?'1':'0';drawAvatarCrop();$('cropScreen').classList.add('show')};image.onerror=()=>{closeAvatarCrop();toast('Не удалось прочитать изображение')};image.src=state.cropUrl});for(const id of ['cropZoom','cropX','cropY'])$(id).addEventListener('input',drawAvatarCrop);$('cropCancel').onclick=closeAvatarCrop;$('cropApply').onclick=()=>{$('cropApply').disabled=true;$('avatarCropCanvas').toBlob(async blob=>{try{if(!blob)throw new Error('Не удалось обрезать изображение');closeAvatarCrop();await uploadCroppedAvatar(blob)}catch(e){toast(e.message)}finally{$('cropApply').disabled=false}},'image/jpeg',.9)};
function renderProjects(list){state.site=state.site||{};state.site.projects=list;$('publishPreview').hidden=true;$('projectList').innerHTML=list.map((p,index)=>'<div class="project"><div class="project-head"><div><div class="project-name">'+esc(p.title)+'</div><div class="project-desc">'+esc(p.description||p.subtitle||'Без описания')+'</div></div><span class="status">'+esc(p.status||'dev')+'</span></div><div class="device-actions"><button class="btn move-project" data-id="'+esc(p.id)+'" data-direction="up" aria-label="Поднять проект" '+(index===0?'disabled':'')+'>↑</button><button class="btn move-project" data-id="'+esc(p.id)+'" data-direction="down" aria-label="Опустить проект" '+(index===list.length-1?'disabled':'')+'>↓</button><button class="btn edit-project" data-id="'+esc(p.id)+'">Изменить</button><button class="btn danger delete-project" data-id="'+esc(p.id)+'">Удалить</button></div></div>').join('')||'<div class="empty">Проектов пока нет.</div>';document.querySelectorAll('.move-project').forEach(b=>b.onclick=async()=>{b.disabled=true;try{const r=await api('site/projects/'+encodeURIComponent(b.dataset.id)+'/move',{method:'POST',body:{direction:b.dataset.direction}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось изменить порядок');renderProjects(r.data.projects||[])}catch(e){b.disabled=false;toast(e.message)}});document.querySelectorAll('.edit-project').forEach(b=>b.onclick=()=>openProject(list.find(p=>p.id===b.dataset.id)||{}));document.querySelectorAll('.delete-project').forEach(b=>b.onclick=()=>ask('Удалить проект?',ok=>ok&&api('site/projects/'+encodeURIComponent(b.dataset.id),{method:'DELETE'}).then(r=>r.data?.ok&&renderProjects(r.data.projects))))}
$('previewProjects').onclick=async function(){
  this.disabled=true;
  const panel=$('publishPreview');
  try {
    const r=await api('site/projects/preview');
    if(!r.data?.ok)throw Error(projectError(r.data?.detail,'Не удалось подготовить предпросмотр.'));
    const {revision,projects,current}=r.data;
    const headline=document.createElement('h3');
    headline.textContent=current?'На сайте уже эта версия':'На сайте будут показаны проекты: '+projects.length;
    panel.replaceChildren(headline);
    for(const project of projects){
      const section=document.createElement('section'),title=document.createElement('strong');
      title.textContent=project.title;
      section.append(title);
      for(const field of [project.subtitle,project.description,project.url,project.tags.join(', '),project.status+' · '+project.years.from+'–'+project.years.to+(project.cover.src?' · с обложкой':'')]){
        if(!field)continue;
        const paragraph=document.createElement('p');paragraph.textContent=field;section.append(paragraph);
      }
      panel.append(section);
    }
    if(!current){
      const publish=document.createElement('button');
      publish.className='btn primary';publish.textContent='Опубликовать на сайте';
      publish.onclick=()=>ask('Заменить публичный список проектов на redvps.site? На сайте будет проектов: '+projects.length+'.',async ok=>{
        if(!ok||publish.disabled||panel.hidden||!publish.isConnected)return;
        publish.disabled=true;
        try{
          const proof=await passkeyAction('projects:publish',{revision});
          const result=await api('site/projects/publish',{method:'POST',body:{revision},headers:proof?{'X-XASS-Action-Proof':proof}:{}});
          if(!result.data?.ok)throw Error(projectError(result.data?.detail,'Не удалось опубликовать проекты.'));
          panel.hidden=true;toast('Опубликовано проектов: '+result.data.count);
        }catch(e){if(e.name!=='NotAllowedError')toast(e.message)}
        finally{publish.disabled=false}
      });
      panel.append(publish);
    }
    panel.hidden=false;
    panel.scrollIntoView({block:'start'});
  }catch(e){toast(e.message)}finally{this.disabled=false}
};

function openProject(p={}){$('projectNotice').hidden=true;const y=new Date().getFullYear();$('projectForm').style.display='block';$('projectFormTitle').textContent=p.id?'Редактировать проект':'Новый проект';$('projectId').value=p.id||'';$('projectTitle').value=p.title||'';$('projectStatus').value=p.status||'dev';$('projectSubtitle').value=p.subtitle||'';$('projectDescription').value=p.description||'';$('projectUrl').value=p.url||'';$('projectFrom').value=p.years?.from||y;$('projectTo').value=p.years?.to||y;$('projectTags').value=(p.tags||[]).join(', ');$('projectCover').value=p.cover?.src||'';$('projectCoverFile').value='';$('projectFeatured').checked=!!p.featured;$('projectForm').scrollIntoView({behavior:'smooth'})}
function projectPayload(){return{id:$('projectId').value,title:$('projectTitle').value,status:$('projectStatus').value,subtitle:$('projectSubtitle').value,description:$('projectDescription').value,url:$('projectUrl').value.trim(),year_from:Number($('projectFrom').value||new Date().getFullYear()),year_to:Number($('projectTo').value||$('projectFrom').value||new Date().getFullYear()),tags:$('projectTags').value.split(',').map(x=>x.trim()).filter(Boolean),cover_type:'image',cover_src:$('projectCover').value,featured:$('projectFeatured').checked}}
function projectError(detail,fallback) {
  if(typeof detail==='string' && detail.trim())return detail;
  const labels={title:'Название',url:'Ссылка',subtitle:'Подзаголовок',description:'Описание',year_from:'Год начала',year_to:'Год окончания',tags:'Теги',cover_src:'Ссылка на обложку',status:'Статус',id:'Идентификатор'};
  const issue=Array.isArray(detail)?detail[0]:detail;
  if(!issue || typeof issue!=='object')return fallback;
  const field=issue.loc?.find(x=>Object.hasOwn(labels,x)), label=labels[field]||'Данные проекта';
  if(field==='year_to'||field==='year_from')return label+': укажите год от 1970 до 2100.';
  if(issue.ctx?.max_length)return label+': превышено ограничение '+Number(issue.ctx.max_length)+'.';
  if(typeof issue.message==='string')return issue.message;
  return label+': проверьте заполнение поля.';
}
async function uploadProjectCover(projectId,file) {
  const headers={'Content-Type':file.type};
  if(initData)headers['X-Telegram-Init-Data']=initData;
  const response=await fetch('/proxy.php?_passthrough=1&_p='+encodeURIComponent('/api/mini/site/projects/'+encodeURIComponent(projectId)+'/cover'),{method:'POST',headers,body:file,credentials:'include'});
  const data=await response.json().catch(()=>({}));
  if(!response.ok||!data?.ok)throw new Error(projectError(data?.detail,response.status===413?'Файл больше ограничения сервера.':'Не удалось загрузить обложку.'));
  return data;
}
$('newProjectBtn').onclick=()=>openProject();
$('cancelProjectBtn').onclick=()=>{$('projectForm').style.display='none'};
$('saveProjectBtn').onclick=async function(){
  const file=$('projectCoverFile').files?.[0], note=$('projectNotice'), body=projectPayload();
  note.hidden=true;
  this.disabled=true;
  this.textContent='Сохраняю…';
  let saved=false;
  try{
    if(!body.title.trim())throw Error('Введите название проекта.');
    if(file?.size>10*1024*1024)throw Error('Обложка больше 10 МБ.');
    if(file&&!/^image\/(jpeg|png|webp)$/i.test(file.type))throw Error('Используйте JPEG, PNG или WebP.');
    if(![body.year_to,body.year_from].every(y=>Number.isInteger(y)&&y>=1970&&y<=2100))throw Error('Укажите год от 1970 до 2100.');
    if(body.year_to<body.year_from)throw Error('Год окончания не может быть раньше начала.');
    let r=await api('site/projects',{method:'POST',body});
    if(!r.data?.ok||!r.data?.project?.id)throw Error(projectError(r.data?.detail,'Проект не сохранён.'));
    saved=true;
    $('projectId').value=r.data.project.id;
    $('projectUrl').value=r.data.project.url||'';
    renderProjects(r.data.projects||[]);
    if(file){
      const cover=await uploadProjectCover(r.data.project.id,file);
      $('projectCover').value=cover.cover_url;
      renderProjects(cover.projects||[]);
    }
    $('projectForm').style.display='none';
    toast(file?'Проект и обложка сохранены':'Проект сохранён');
  }catch(e){
    note.textContent=(saved?'Проект уже сохранён. Повторите загрузку обложки. ':'')+(e.message||'Ошибка сохранения.');
    note.hidden=false;
    note.scrollIntoView({block:'nearest'});
  }finally{this.disabled=false;this.textContent='Сохранить'}
};
function telegramHealth(t) {
    if (!t.configured) return 'не настроен';
    const p = t.polling;
    if (!p) return t.mode === 'webhook' ? (t.webhook_ready === false ? 'вебхук отключён: проверьте секрет и путь' : 'вебхук · доставка не проверена') : 'опрос · нет данных';
    const labels = {starting:'подключение',online:'на связи',stale:'давно нет ответа',retrying:'нет связи',
        rate_limited:'ограничение Telegram',conflict:'конфликт с другим ботом или вебхуком',unauthorized:'проверьте токен',
        handler_error:'ошибка обработки',stopped:'остановлен',interrupted:'прерван',unconfigured:'не настроен'};
    const parts = [labels[p.state] || 'нет данных'];
    if (p.last_ok_seconds != null) parts.push('ответ ' + p.last_ok_seconds + ' с назад');
    if (p.retry_in_seconds > 0) parts.push('повтор через ' + p.retry_in_seconds + ' с');
    return parts.join(' · ');
}
async function loadDiagnostics(copy=false){try{const r=await api('diagnostics');if(!r.data?.ok)throw new Error(r.data?.detail||'Диагностика недоступна');const d=r.data,text=['Backend XASS '+d.app_version,'База: '+d.database.status,'Сайт: '+d.connection.status+(d.connection.latency_ms!=null?' · '+d.connection.latency_ms+' мс':''),'Telegram: '+telegramHealth(d.telegram),'Архив: '+d.archive.targets+' хранилищ · '+d.archive.media+' медиа','Диск: '+valueText(d.storage.disk_used_percent,'%')+' · свободно '+valueText(d.storage.disk_free_gb,' ГБ'),'Обновления: '+(d.updates.has_updates?'доступны':'актуально'),'Конфигурация: '+(d.configuration.ok?'OK':d.configuration.issues.join('; '))].join('\n');$('diagnosticResult').textContent=text;if(copy)await copyText(JSON.stringify(d,null,2));if(copy)toast('Безопасный отчёт скопирован')}catch(e){$('diagnosticResult').textContent=e.message||'Ошибка диагностики';toast(e.message)}}$('copyDiag').onclick=()=>loadDiagnostics(true);document.querySelectorAll('[data-diag-action]').forEach(btn=>btn.onclick=()=>{const action=btn.dataset.diagAction,run=async()=>{btn.disabled=true;try{if(action==='test-notification'){const r=await api('diagnostics/test-notification',{method:'POST'});if(!r.data?.ok)throw new Error(r.data?.detail||'Тест не выполнен');toast('Тестовое уведомление создано');loadNotifications();return}const dangerous=['restart_backend','rollback_update'].includes(action),proof=dangerous?await passkeyAction('diagnostics:'+action):'',source=(state.boot?.sources||[]).find(x=>x.is_online)?.source_name||'',r=await api('diagnostics/action',{method:'POST',headers:{'X-XASS-Action-Proof':proof},body:{action,source_name:source}});if(!r.data?.ok)throw new Error(r.data?.detail||'Действие не выполнено');toast(r.data.message||'Готово');loadDiagnostics()}catch(e){if(e?.name!=='NotAllowedError')toast(e.message)}finally{btn.disabled=false}};['restart_backend','rollback_update'].includes(action)?ask('Выполнить опасное действие восстановления?',ok=>ok&&run()):run()});
$('logoutBtn').onclick=()=>{document.dispatchEvent(new Event('xass:logout'));return pwaApi('logout',{method:'POST'}).then(()=>location.reload())};
$('logoutAllBtn').onclick=()=>ask('Завершить все standalone-сеансы XASS? На каждом устройстве потребуется новый вход.',async ok=>{if(!ok)return;try{const proof=await passkeyAction('sessions:logout-all'),r=await pwaApi('logout-all',{method:'POST',headers:{'X-XASS-Action-Proof':proof}});if(!r.data?.ok)throw new Error(r.data?.detail||'Не удалось завершить сеансы');document.dispatchEvent(new Event('xass:logout'));location.reload()}catch(e){if(e?.name!=='NotAllowedError')toast(e.message)}});
$('revokePairBtn').onclick=()=>{
  const ticket=pairEpoch;
  ask('Отозвать активный код привязки? Уже использованный код нельзя применить повторно.',async ok=>{
    if(!ok||ticket!==pairEpoch||$('pairBtn').disabled||$('monitorPair').disabled)return;
    $('pairBtn').disabled=$('monitorPair').disabled=true;
    try{
      const r=await api('agents/pair-code/revoke',{method:'POST'});
      if(r.data?.ok){clearPcPair();toast('Код привязки отозван');}
      else toast('Не удалось отозвать код');
    }catch{toast('Нет ответа сервера. Проверьте соединение и повторите отзыв.');}
    finally{$('pairBtn').disabled=$('monitorPair').disabled=false;}
  });
};
function loginReadiness(config={}){
  if (config.mini_app_signed_login) {
    const username = String(config.bot_username || '');
    const link = /^[a-zA-Z0-9_]{5,32}$/.test(username)
      ? '<a class="btn primary" href="https://t.me/'+username+'?start=webapp" rel="noopener noreferrer">Открыть XASS в Telegram</a>' : '';
    return '<div class="login-readiness"><h3>Вход через Telegram</h3><p>Откройте личный чат с ботом и нажмите «Открыть XASS».</p>'+link+'</div>';
  }
  const req=config.requirements||{},labels={bot_token:'BOT_TOKEN найден',bot_username:'Бот определён',owner_user_id:'OWNER_USER_ID настроен',https:'HTTPS доступен'},rows=Object.keys(labels).map(key=>'<div class="ready-row '+(req[key]?'ok':'bad')+'"><span class="ready-icon">'+(req[key]?'✓':'!')+'</span><span>'+labels[key]+'</span></div>').join('');return'<div class="login-readiness"><h3>Локальная готовность XASS</h3><p>Это отдельная проверка сервера. Состояние /setdomain может подтвердить только Telegram.</p>'+rows+'</div>'}
async function initPwa(){$('deny').style.display='none';$('login').style.display='none';$('loader').style.display='flex';try{const pairToken=new URLSearchParams(location.hash.replace(/^#/,''));const token=pairToken.get('pair')||'';if(token){const exchange=await pwaApi('exchange',{method:'POST',body:{token}});if(exchange.status!==200||!exchange.data?.ok)throw new Error(exchange.data?.detail||'Одноразовая ссылка недействительна');history.replaceState(null,'',location.pathname+location.search);return loadBoot()}const r=await pwaApi('config');if(r.status!==200||!r.data?.ok)throw new Error(r.data?.detail||'Не удалось проверить вход');const config=r.data;state.pwaConfig=config;if(config.authenticated)return loadBoot();$('loader').style.display='none';$('login').style.display='block';$('telegramWidget').replaceChildren();$('passkeyLoginBtn').style.display=config.passkey_available?'block':'none';$('passkeyLoginBtn').onclick=async()=>{const button=$('passkeyLoginBtn');button.disabled=true;try{await passkeyAuthenticate('login');$('login').style.display='none';$('loader').style.display='flex';await loadBoot()}catch(e){toast(passkeyErrorMessage(e))}finally{button.disabled=false}};if(!config.login_ready){$('telegramWidget').innerHTML=loginReadiness(config)+'<div class="ios-help">Откройте свежую одноразовую ссылку, созданную внутри Telegram Mini App — для неё BotFather не нужен.</div>';return}window.onTelegramAuth=async user=>{try{const login=await pwaApi('login',{method:'POST',body:user});if(login.status!==200||!login.data?.ok)throw new Error(login.data?.detail||'Вход отклонён');$('login').style.display='none';$('loader').style.display='flex';await loadBoot()}catch(e){toast(e.message)}};const script=document.createElement('script');script.async=true;script.src='https://telegram.org/js/telegram-widget.js?22';script.dataset.telegramLogin=config.bot_username;script.dataset.size='large';script.dataset.userpic='false';script.dataset.radius='12';script.dataset.onauth='onTelegramAuth(user)';script.onerror=()=>{$('telegramWidget').innerHTML='<div class="login-readiness"><h3>Виджет Telegram не загрузился</h3><p>Вернитесь в Telegram Mini App и создайте одноразовую ссылку для iPhone. Она работает без Login Widget и проверки /setdomain.</p></div>'};$('telegramWidget').appendChild(script)}catch(e){showDeny(e.message||'Не удалось войти')}}
function updateOnlineState(){if(!$('app').hidden){$('headStatus').textContent=navigator.onLine?'Проверка связи…':'Нет интернета';$('headDot').className='dot'}}window.addEventListener('online',()=>{updateOnlineState();if(!$('app').hidden||initData)loadBoot();else initPwa()});window.addEventListener('offline',()=>{updateOnlineState();toast('Нет интернета — данные на экране могли устареть')});
function setupServiceWorker(){
  if(!('serviceWorker'in navigator)||(typeof demo!=='undefined'&&demo))return;
  const wasControlled=!!navigator.serviceWorker.controller;
  const reloadButton=document.createElement('button');
  reloadButton.id='reloadPwaBtn';reloadButton.className='btn blue';reloadButton.textContent='Обновить приложение';reloadButton.hidden=true;
  $('installPwaBtn').after(reloadButton);
  reloadButton.onclick=()=>{
    if(state.profileDirty)ask('Есть несохранённые изменения. Обновить страницу?',ok=>ok&&location.reload());
    else location.reload();
  };
  navigator.serviceWorker.addEventListener('message',event=>{
    if(event.data?.type!=='XASS_SW_UPDATED'||!wasControlled)return;
    // Never interrupt a one-time login, Passkey prompt or unsaved form.
    reloadButton.hidden=false;
    toast('Новая версия готова. Нажмите «Обновить приложение» в разделе iPhone.');
  });
  navigator.serviceWorker.register('/sw.js',{updateViaCache:'none'}).then(registration=>{
    const check=()=>registration.update().catch(error=>console.warn('XASS service worker update failed',error));
    check();setInterval(check,60*60*1000);
  }).catch(error=>{console.warn('XASS service worker registration failed',error);toast('Offline-режим пока недоступен')});
}
setupServiceWorker();
window.XASS={api,pwaApi,state,ask,toast,esc,copyText,passkeyAction,agentActionBinding,loadBoot,showView,age,valueText,isPc,demo,initData};
demo||initData?loadBoot():initPwa();
})();
</script>
<script src="/assets/xass-e2e.js?v=0140"></script>
<script src="/assets/miniapp-control-center.js?v=0226"></script>
<script src="/assets/miniapp-music.js?v=0224"></script>
<script src="/assets/miniapp-presentation.js?v=0224"></script>
<script src="/assets/miniapp-hermes.js?v=0171"></script>
<script src="/assets/miniapp-server-migration.js?v=0140"></script>
<script src="/assets/miniapp-device-key.js?v=0140"></script>
<script src="/assets/miniapp-themes.js?v=0170"></script>
<script src="/assets/miniapp-xaips.js?v=0223"></script>
<script src="/assets/miniapp-pair.js?v=0223"></script>
<script src="/assets/miniapp-channel.js?v=0223"></script>
<script src="/assets/miniapp-transfer.js?v=0220"></script>
<script src="/assets/miniapp-screen.js?v=0220"></script>
<script src="/assets/miniapp-link.js?v=0223"></script>
<script src="/assets/miniapp-models.js?v=0220"></script>
<script src="/assets/miniapp-archive.js?v=0221"></script>
<script src="/assets/miniapp-assistant.js?v=0220"></script>
<script src="/assets/miniapp-studio.js?v=0223"></script>
</body></html>
