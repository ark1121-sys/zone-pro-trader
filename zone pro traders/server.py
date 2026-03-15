import http.server
import socketserver
import requests
import sys
import re
import os
import json
import ssl
import urllib.parse
from bs4 import BeautifulSoup

PORT = 8000
try:
    PORT = int(os.environ.get('PORT', PORT))
except:
    pass
if len(sys.argv) > 1:
    try:
        PORT = int(sys.argv[1])
    except:
        pass
CHARTINK_BASE = "https://chartink.com"
FIREBASE_DB_URL = "https://zone-pro-trader-a7870-default-rtdb.firebaseio.com"
RUNTIME_STORE = {"trades": {}}
FIREBASE_AUTH = os.environ.get('FIREBASE_AUTH')

class ProxyHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        # 1. Handle API request for data
        if self.path == '/api/pdh-data':
            self.handle_pdh_data()
            return
            
        if self.path == '/api/swing-data':
            self.handle_swing_data()
            return

        if self.path == '/api/ipo-data':
            self.handle_ipo_data()
            return

        if self.path == '/api/pdl-data':
            self.handle_pdl_data()
            return

        if self.path.startswith('/api/db/ping'):
            self.handle_db_ping()
            return
        if self.path.startswith('/api/trades'):
            self.handle_trades_list()
            return

        # 2. Handle main proxy page (Keep for reference or fallback)
        if self.path == '/pdh-proxy':
            self.handle_chartink_page()
            return

        # 2. Proxy specific paths to Chartink
        # Chartink uses /screener, /build (assets), /uploads, /cdn-cgi
        proxy_prefixes = ['/screener', '/build', '/uploads', '/cdn-cgi', '/imgs']
        if any(self.path.startswith(prefix) for prefix in proxy_prefixes):
            self.handle_proxy_request('GET')
            return

        # 3. Serve local files (fallback)
        if self.path == '/':
            self.path = '/index.html'
        
        # Check if file exists locally (decode URL encoding first)
        decoded_path = urllib.parse.unquote(self.path).split('?')[0]
        if not os.path.exists(os.path.join(os.getcwd(), decoded_path.lstrip('/'))):
            # If local file not found, try proxying to Chartink (e.g. favicon)
            self.handle_proxy_request('GET')
            return
            
        super().do_GET()

    def do_POST(self):
        # Proxy all POST requests that match Chartink paths
        proxy_prefixes = ['/screener', '/build', '/uploads', '/cdn-cgi']
        if any(self.path.startswith(prefix) for prefix in proxy_prefixes):
            self.handle_proxy_request('POST')
        else:
            if self.path.startswith('/api/trades'):
                self.handle_trades_add()
            else:
                self.send_error(404, "Not Found")

    def _send_json(self, status, data):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps(data).encode('utf-8'))

    def _firebase_url(self, path):
        path = path.strip('/')
        base = f"{FIREBASE_DB_URL}/{path}.json"
        # Prefer per-request token from header, then query, then env
        token = self.headers.get('X-FIREBASE-ID-TOKEN')
        if not token:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            token = (qs.get('idToken') or [None])[0]
        if not token:
            token = FIREBASE_AUTH
        if token:
            return f"{base}?auth={token}"
        return base

    def _get_uid(self):
        uid = self.headers.get('X-UID')
        if not uid:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            uid = (qs.get('uid') or [None])[0]
        return uid

    def handle_db_ping(self):
        try:
            url = self._firebase_url('')
            r = requests.get(url, timeout=8)
            ok = (r.status_code == 200)
            self._send_json(200, {"ok": ok, "status": r.status_code})
        except Exception as e:
            self._send_json(500, {"ok": False, "error": str(e)})

    def handle_trades_list(self):
        try:
            uid = self._get_uid()
            if not uid:
                self._send_json(400, {"error": "uid required"})
                return
            url = self._firebase_url(f"trades/{uid}")
            r = requests.get(url, timeout=10)
            if r.status_code == 200:
                data = r.json() or {}
            else:
                # Fallback to in-memory storage
                data = RUNTIME_STORE["trades"].get(uid, {})
            items = []
            for k, v in data.items():
                if isinstance(v, dict):
                    v["id"] = k
                    items.append(v)
            self._send_json(200, {"items": items})
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def handle_trades_add(self):
        try:
            uid = self._get_uid()
            if not uid:
                self._send_json(400, {"error": "uid required"})
                return
            content_length = int(self.headers.get('Content-Length', 0))
            body = {}
            if content_length > 0:
                raw = self.rfile.read(content_length)
                try:
                    body = json.loads(raw.decode('utf-8'))
                except:
                    body = {}
            body.setdefault("createdAt", int(__import__('time').time() * 1000))
            url = self._firebase_url(f"trades/{uid}")
            r = requests.post(url, json=body, timeout=10)
            if r.status_code in (200, 201):
                res = r.json() or {}
                self._send_json(200, {"id": res.get("name"), "ok": True})
            else:
                uid_bucket = RUNTIME_STORE["trades"].setdefault(uid, {})
                new_id = "local_" + str(len(uid_bucket) + 1)
                uid_bucket[new_id] = dict(body)
                self._send_json(200, {"id": new_id, "ok": True, "storage": "runtime"})
        except Exception as e:
            self._send_json(500, {"error": str(e)})

    def handle_ipo_data(self):
        url = "https://ipowatch.in/ipo-grey-market-premium-latest-ipo-gmp/"
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            }
            response = requests.get(url, headers=headers, timeout=10)
            
            if response.status_code != 200:
                self.send_error(500, f"IPO Watch fetch failed: {response.status_code}")
                return

            soup = BeautifulSoup(response.text, 'html.parser')
            tables = soup.find_all('table')
            
            data = []
            
            # Process Table 0 (Mainboard IPOs usually) and Table 1 (SME IPOs usually)
            # We will combine them or label them
            for i, table in enumerate(tables):
                if i > 1: break # Limit to first 2 tables (usually active ones)
                
                rows = table.find_all('tr')
                if not rows: continue
                
                # Extract headers
                headers_list = [th.get_text(strip=True) for th in rows[0].find_all(['th', 'td'])]
                
                # Extract rows
                table_rows = []
                for row in rows[1:]:
                    cols = [td.get_text(strip=True) for td in row.find_all('td')]
                    if cols:
                        table_rows.append(cols)
                
                data.append({
                    "title": "Mainboard IPOs" if i == 0 else "SME IPOs",
                    "headers": headers_list,
                    "rows": table_rows
                })

            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(data).encode('utf-8'))

        except Exception as e:
            self.send_error(500, f"Error processing IPO data: {str(e)}")

    def handle_pdl_data(self):
        url = "https://chartink.com/screener/pdl-breakdown-stocks"
        try:
            session = requests.Session()
            
            # 1. Fetch main page
            headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": "https://chartink.com/"
            }
            response = session.get(url, headers=headers)
            
            if response.status_code != 200:
                self.send_error(500, f"Chartink fetch failed: {response.status_code}")
                return

            # 2. Extract CSRF Token
            soup = BeautifulSoup(response.text, 'html.parser')
            csrf_meta = soup.find('meta', {'name': 'csrf-token'})
            if not csrf_meta:
                self.send_error(500, "Could not find CSRF token")
                return
            csrf_token = csrf_meta['content']

            # 3. Extract scan_json -> scan_clause
            scan_json_match = re.search(r':scan-json=\'([^\']+)\'', response.text)
            if not scan_json_match:
                 scan_json_match = re.search(r':scan-json="([^"]+)"', response.text)
            
            if not scan_json_match:
                self.send_error(500, "Could not extract scan_json")
                return

            import html
            scan_json_str = html.unescape(scan_json_match.group(1))
            scan_data = json.loads(scan_json_str)
            
            # Use atlas_query or scan_clause string
            scan_clause = scan_data.get('scan_clause')
            if not scan_clause:
                scan_clause = scan_data.get('atlas_query')
            
            if not scan_clause:
                 self.send_error(500, "Could not find scan_clause or atlas_query")
                 return

            # 4. POST to process
            post_url = "https://chartink.com/screener/process"
            post_headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "*/*",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-CSRF-TOKEN": csrf_token,
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://chartink.com",
                "Referer": url,
            }
            
            post_data = {"scan_clause": scan_clause}
            post_response = session.post(post_url, data=post_data, headers=post_headers)
            
            # 5. Return JSON to frontend
            self.send_response(post_response.status_code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*') # Allow CORS for our frontend
            self.end_headers()
            self.wfile.write(post_response.content)

        except Exception as e:
            self.send_error(500, str(e))

    def handle_pdh_data(self):
        url = "https://chartink.com/screener/copy-cpr-by-kgs-r1-pdh-broken-1344"
        try:
            session = requests.Session()
            
            # 1. Fetch main page
            headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": "https://chartink.com/"
            }
            response = session.get(url, headers=headers)
            
            if response.status_code != 200:
                self.send_error(500, f"Chartink fetch failed: {response.status_code}")
                return

            # 2. Extract CSRF Token
            soup = BeautifulSoup(response.text, 'html.parser')
            csrf_meta = soup.find('meta', {'name': 'csrf-token'})
            if not csrf_meta:
                self.send_error(500, "Could not find CSRF token")
                return
            csrf_token = csrf_meta['content']

            # 3. Extract scan_json -> scan_clause
            scan_json_match = re.search(r':scan-json=\'([^\']+)\'', response.text)
            if not scan_json_match:
                 scan_json_match = re.search(r':scan-json="([^"]+)"', response.text)
            
            if not scan_json_match:
                self.send_error(500, "Could not extract scan_json")
                return

            import html
            scan_json_str = html.unescape(scan_json_match.group(1))
            scan_data = json.loads(scan_json_str)
            
            # Use atlas_query or scan_clause string
            scan_clause = scan_data.get('scan_clause')
            if not scan_clause:
                scan_clause = scan_data.get('atlas_query')
            
            if not scan_clause:
                 self.send_error(500, "Could not find scan_clause or atlas_query")
                 return

            # 4. POST to process
            post_url = "https://chartink.com/screener/process"
            post_headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "*/*",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-CSRF-TOKEN": csrf_token,
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://chartink.com",
                "Referer": url,
            }
            
            post_data = {"scan_clause": scan_clause}
            post_response = session.post(post_url, data=post_data, headers=post_headers)
            
            # 5. Return JSON to frontend
            self.send_response(post_response.status_code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*') # Allow CORS for our frontend
            self.end_headers()
            self.wfile.write(post_response.content)

        except Exception as e:
            self.send_error(500, str(e))

    def handle_swing_data(self):
        url = "https://chartink.com/screener/swing-trade-breakout-strategy-10-20-gains"
        try:
            session = requests.Session()
            
            # 1. Fetch main page
            headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": "https://chartink.com/"
            }
            response = session.get(url, headers=headers)
            
            if response.status_code != 200:
                self.send_error(500, f"Chartink fetch failed: {response.status_code}")
                return

            # 2. Extract CSRF Token
            soup = BeautifulSoup(response.text, 'html.parser')
            csrf_meta = soup.find('meta', {'name': 'csrf-token'})
            if not csrf_meta:
                self.send_error(500, "Could not find CSRF token")
                return
            csrf_token = csrf_meta['content']

            # 3. Extract scan_json -> scan_clause
            scan_json_match = re.search(r':scan-json=\'([^\']+)\'', response.text)
            if not scan_json_match:
                 scan_json_match = re.search(r':scan-json="([^"]+)"', response.text)
            
            if not scan_json_match:
                self.send_error(500, "Could not extract scan_json")
                return

            import html
            scan_json_str = html.unescape(scan_json_match.group(1))
            scan_data = json.loads(scan_json_str)
            
            # Use atlas_query or scan_clause string
            scan_clause = scan_data.get('scan_clause')
            if not scan_clause:
                scan_clause = scan_data.get('atlas_query')
            
            if not scan_clause:
                 self.send_error(500, "Could not find scan_clause or atlas_query")
                 return

            # 4. POST to process
            post_url = "https://chartink.com/screener/process"
            post_headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "*/*",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-CSRF-TOKEN": csrf_token,
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://chartink.com",
                "Referer": url,
            }
            
            post_data = {"scan_clause": scan_clause}
            post_response = session.post(post_url, data=post_data, headers=post_headers)
            
            # 5. Return JSON to frontend
            self.send_response(post_response.status_code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*') # Allow CORS for our frontend
            self.end_headers()
            self.wfile.write(post_response.content)

        except Exception as e:
            self.send_error(500, str(e))

    def handle_chartink_page(self):
        # Fetch the specific scanner page
        url = f"{CHARTINK_BASE}/screener/copy-cpr-by-kgs-r1-pdh-broken-1344"
        try:
            # Forward headers (Cookie is crucial)
            headers = self.get_forward_headers()
            
            # Use a session to handle redirects and cookies automatically
            # But we want to manually control cookies to/from client
            response = requests.get(url, headers=headers, allow_redirects=True)
            
            # Content Modification
            content = response.text
            
            # Inject CSS to hide clutter
            # We hide everything except #root (where the app lives)
            # And inside #root, we hide nav/footer/ads
            css_injection = '''
            <style>
                /* Global hiding */
                body { background-color: #fff !important; overflow-x: hidden !important; }
                
                /* Hide Chartink UI elements */
                nav, header, footer, .footer, .navbar, .adsbygoogle, .sidebar-wrapper, .sidebar { display: none !important; }
                
                /* Hide ad containers specifically */
                div[id^="google_ads"], .ad-container { display: none !important; }
                
                /* Maximize table width */
                .container, .container-fluid { max-width: 100% !important; padding: 0 !important; margin: 0 !important; }
                #root { padding: 10px !important; }
                
                /* Hide the description part of the scanner */
                .scan-header, .scan-description, .alert-box { display: none !important; }
                
                /* Hide "Copy" buttons and extra actions */
                .card-header { display: none !important; }
                
                /* Make the table container full height/width */
                .card-body { padding: 0 !important; }
                
                /* Ensure table is visible */
                table { width: 100% !important; }
            </style>
            '''
            
            # Inject before </head>
            content = content.replace('</head>', css_injection + '</head>')
            
            # DO NOT rewrite URLs to absolute. Let them be relative.
            # Relative URLs like /build/assets/... will hit our proxy logic.
            # Relative URLs like /screener/process will hit our proxy logic.
            # This ensures cookies are sent correctly to localhost and forwarded.
            
            # Send response
            self.send_response(response.status_code)
            self.send_header('Content-Type', response.headers.get('Content-Type', 'text/html'))
            
            # Forward Set-Cookie headers, but rewritten for localhost
            self.forward_set_cookies(response.headers)
            
            self.end_headers()
            self.wfile.write(content.encode('utf-8'))
            
        except Exception as e:
            self.send_error(500, str(e))

    def handle_proxy_request(self, method):
        url = f"{CHARTINK_BASE}{self.path}"
        try:
            headers = self.get_forward_headers()
            
            # Forward body for POST
            data = None
            if method == 'POST':
                content_length = int(self.headers.get('Content-Length', 0))
                if content_length > 0:
                    data = self.rfile.read(content_length)

            # Send request to Chartink
            # Disable auto-redirects for API calls? Usually fine to follow.
            # But for assets, follow.
            if method == 'GET':
                response = requests.get(url, headers=headers, allow_redirects=True)
            else:
                response = requests.post(url, headers=headers, data=data, allow_redirects=True)
            
            # Send response back to client
            self.send_response(response.status_code)
            
            # Forward all headers except some hop-by-hop
            hop_by_hop = ['connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailers', 'transfer-encoding', 'upgrade', 'content-encoding', 'content-length']
            for k, v in response.headers.items():
                if k.lower() not in hop_by_hop:
                    self.send_header(k, v)
            
            # Forward Set-Cookie specially
            self.forward_set_cookies(response.headers)
            
            self.end_headers()
            self.wfile.write(response.content)
            
        except Exception as e:
            print(f"Proxy Error for {url}: {e}")
            self.send_error(500, str(e))

    def get_forward_headers(self):
        headers = {}
        # Forward specific headers
        # User-Agent is important to look like a browser
        headers['User-Agent'] = self.headers.get('User-Agent', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
        headers['Accept'] = self.headers.get('Accept', '*/*')
        headers['Accept-Language'] = self.headers.get('Accept-Language', 'en-US,en;q=0.9')
        
        # Forward Origin/Referer if present, but rewrite them?
        # Chartink expects Origin: https://chartink.com
        if 'Origin' in self.headers:
            headers['Origin'] = CHARTINK_BASE
        if 'Referer' in self.headers:
            # If referer is localhost, rewrite to chartink
            ref = self.headers['Referer']
            if 'localhost' in ref or '127.0.0.1' in ref:
                # Rewrite to the screener URL or base
                headers['Referer'] = f"{CHARTINK_BASE}/screener/copy-cpr-by-kgs-r1-pdh-broken-1344"
            else:
                headers['Referer'] = ref
        else:
             # Force a referer for the main page fetch
             headers['Referer'] = f"{CHARTINK_BASE}/screener/copy-cpr-by-kgs-r1-pdh-broken-1344"

        # Forward CSRF token if present
        if 'X-CSRF-TOKEN' in self.headers:
            headers['X-CSRF-TOKEN'] = self.headers['X-CSRF-TOKEN']
        if 'X-Requested-With' in self.headers:
            headers['X-Requested-With'] = self.headers['X-Requested-With']

        # Forward Content-Type
        if 'Content-Type' in self.headers:
            headers['Content-Type'] = self.headers['Content-Type']

        # Forward Cookie
        if 'Cookie' in self.headers:
            headers['Cookie'] = self.headers['Cookie']
            
        return headers

    def forward_set_cookies(self, response_headers):
        if 'Set-Cookie' in response_headers:
            # requests merges multiple Set-Cookie headers, which is annoying.
            # But response.headers is a CaseInsensitiveDict where getting 'Set-Cookie' might return only the last one or joined?
            # Actually requests.models.Response.cookies is a CookieJar.
            # Better to iterate over the raw headers or cookie jar?
            # requests combines headers with comma. Set-Cookie with comma is bad.
            # But let's try to just clean up the value.
            
            # A better way is to iterate over response.cookies
            pass 
            # We can't easily get raw multiple headers from requests object in a standard way without accessing .raw
            # But SimpleHTTPRequestHandler expects send_header calls.
            
            # Let's try to access the raw headers if possible, or just use what we have.
            # If we just forward 'Set-Cookie', we need to strip Domain/Secure.
            
            # Check if there are multiple Set-Cookie headers?
            # response.raw.headers.getlist('Set-Cookie') would work if stream=True maybe?
            
            # Simple approach: use the string value and clean it.
            cookie_val = response_headers.get('Set-Cookie')
            if cookie_val:
                # Remove Domain=...; 
                cookie_val = re.sub(r'Domain=[^;]+;?', '', cookie_val, flags=re.IGNORECASE)
                # Remove Secure;
                cookie_val = re.sub(r'Secure;?', '', cookie_val, flags=re.IGNORECASE)
                # Remove SameSite=...; (allow lax/strict/none on localhost)
                cookie_val = re.sub(r'SameSite=[^;]+;?', '', cookie_val, flags=re.IGNORECASE)
                
                self.send_header('Set-Cookie', cookie_val)

if __name__ == '__main__':
    # Allow address reuse
    socketserver.TCPServer.allow_reuse_address = True
    
    # Create the server
    with socketserver.TCPServer(("", PORT), ProxyHandler) as httpd:
        print(f"Serving on http://localhost:{PORT}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
