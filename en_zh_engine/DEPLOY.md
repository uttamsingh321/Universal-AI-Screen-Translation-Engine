# Deploying the Universal Translation API for `https://xhr.ismartux.com/`

## 1. Run the Production Translation API Server
On your Linux/Windows server (or Docker/VM):

```bash
cd /path/to/universal-translation-engine
pip install flask flask-cors gevent gunicorn
ALLOWED_ORIGINS="https://xhr.ismartux.com" gunicorn -w 2 -k gevent -b 0.0.0.0:8000 wsgi:app
```

Or on Windows directly:
```powershell
$env:ALLOWED_ORIGINS="https://xhr.ismartux.com"
python -m src.api.server
```

## 2. Reverse Proxy Behind Nginx (`https://xhr.ismartux.com/api/translate`)
Add this block inside your `xhr.ismartux.com` HTTPS Nginx `server {}` config so browser requests stay same-origin HTTPS:

```nginx
location /api/translate {
    proxy_pass http://127.0.0.1:8000/translate;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
}

location /universal-translator.js {
    proxy_pass http://127.0.0.1:8000/universal-translator.js;
}
```

## 3. Connect to Your Existing `EN` Navbar Button
Add 1 line to your frontend `index.html`:

```html
<script
  src="/universal-translator.js"
  data-api-url="/api/translate"
  data-app-id="xhr-ismartux-web"
  data-target="zh-CN"
  data-auto-mount="false"
></script>
```

Then in your React navbar `EN` button `onClick`:

```jsx
<button
  data-ut-ignore="true"
  onClick={async () => {
    await window.UniversalTranslator.toggle();
    setLang(window.UniversalTranslator.isEnabled() ? "中文" : "EN");
  }}
>
  {lang}
</button>
```

Clicking `EN` translates the entire page (and any newly opened tabs, tables, modals, or routes) into Chinese (`zh-CN`), and clicking `中文` restores English in ~0 ms.
