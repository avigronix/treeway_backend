# Cloudflare: full protection + event day (security #10, 8 Dec)

## Why the site went down on "Full (strict)"

Checked on 8 Dec, straight on the server (94.136.187.26):

- nginx answers only on **port 80**. Nothing answers on **port 443**.
- So Cloudflare has to stay on "Flexible": Cloudflare → server over plain http.
- On "Full (strict)", Cloudflare connects to port 443. Nobody is there, so every visitor gets **Error 521**.
- The old repo nginx files also needed `/etc/letsencrypt/...` certificates. Those do not exist on the server, so
  `nginx -t` failed with them too.

The fix:

1. Put a **Cloudflare Origin Certificate** on the server (free, valid 15 years, no certbot, no renewals).
2. Open port 443.
3. Use the new `deploy/nginx/*.conf`.
4. Only then switch Cloudflare to "Full (strict)".

The new nginx files also:

- **Let only Cloudflare in.** Anyone using the server IP directly gets the connection closed, so nobody can go
  around Cloudflare.
- **Pass the real member IP to the app.** Before, every member looked like a Cloudflare IP, so the per-IP limits
  were shared by many members.

Only the zone **treeway.co.in** changes. Leave **avigronix.com** on "Flexible": other apps use that zone, and
`treeway.avigronix.com` only redirects to treeway.co.in over port 80.

---

## Part 1: get ready (the site keeps running, about 15 minutes)

1. **Make the certificate.** In Cloudflare, open zone `treeway.co.in`, then SSL/TLS → Origin Server →
   **Create Certificate**.
   - Private key type: RSA (2048).
   - Hostnames: `treeway.co.in` and `*.treeway.co.in`.
   - Validity: 15 years.
   - Click Create.
   - Keep the page open. **The private key is shown only once.**

2. **Save it on the server:**

   ```bash
   sudo mkdir -p /etc/ssl/treeway
   sudo nano /etc/ssl/treeway/origin.pem    # paste "Origin Certificate", save
   sudo nano /etc/ssl/treeway/origin.key    # paste "Private Key", save
   sudo chmod 600 /etc/ssl/treeway/origin.key
   ```

   Never put the key in git or chat.

3. **Open port 443:**

   ```bash
   sudo ufw status            # if "active" and 443 is not listed:
   sudo ufw allow 443/tcp
   ```

   If the Contabo panel has a firewall on, allow 443 there too.

4. **Copy the shared nginx files and make the Cloudflare IP lists:**

   ```bash
   cd /var/www/treeway_backend          # after the release that has this file
   sudo mkdir -p /etc/nginx/treeway
   sudo cp deploy/nginx/treeway-headers.conf deploy/nginx/treeway-proxy.conf /etc/nginx/treeway/
   sudo bash deploy/scripts/update_cloudflare_ips.sh     # must end with "Cloudflare IP lists updated"
   ```

   Add the monthly cron line from `deploy/monitor/README.md` (Cloudflare changes its IPs sometimes).

5. **Find and back up today's Treeway nginx file:**

   ```bash
   grep -l "treeway" /etc/nginx/sites-enabled/*
   mkdir -p ~/nginx-backup && sudo cp -L /etc/nginx/sites-enabled/* ~/nginx-backup/
   ```

   **Stop here if** the Treeway file also has other apps' domains in it (`grep server_name <file>`). Send me that
   file's server_name lines first.

## Part 2: the switch (at a quiet time: not 17:30–18:30, not 23:30–01:30, never on an event day)

From step 6 to step 8 the site shows "too many redirects" for about 1 minute. Do these steps one after another.

6. **Put in the new files and remove the old Treeway link:**

   ```bash
   cd /var/www/treeway_backend
   sudo cp deploy/nginx/treeway-api.conf /etc/nginx/sites-available/treeway-api
   sudo cp deploy/nginx/treeway-web.conf /etc/nginx/sites-available/treeway-web
   sudo rm /etc/nginx/sites-enabled/<old treeway file from step 5>
   sudo ln -sf ../sites-available/treeway-api /etc/nginx/sites-enabled/treeway-api
   sudo ln -sf ../sites-available/treeway-web /etc/nginx/sites-enabled/treeway-web
   sudo nginx -t
   ```

   `nginx -t` must say **successful**. If it does not, do not reload: see "Going back" below.

7. **Reload nginx and test it on the server:**

   ```bash
   sudo systemctl reload nginx
   curl -sk --resolve treeway.co.in:443:127.0.0.1 https://treeway.co.in/api/v1/health
   ```

   The curl must print `"msg":"ok"`.

8. **Switch Cloudflare** (zone treeway.co.in): SSL/TLS → Overview → **Full (strict)**.

9. **Check it:**
   - On a phone, open https://treeway.co.in. Log in and open the wallet.
   - On your laptop:

     ```bash
     curl -sI https://treeway.co.in/sw.js      # cache-control: no-cache, strict-transport-security
     curl -s https://treeway.co.in/api/v1/health
     curl -m 5 -sI -H "Host: treeway.co.in" http://94.136.187.26/   # must FAIL (empty reply): no way around Cloudflare
     ```

   - Open the site on your laptop, then run `sudo tail -3 /var/log/nginx/access.log` on the server.
     It must show your own IP (see whatismyip.com), not a Cloudflare one (104.x, 172.64–71.x).

**Going back** (any step fails, or the site is down after step 8):

1. In Cloudflare, set SSL/TLS back to **Flexible**.
2. On the server:

   ```bash
   sudo rm /etc/nginx/sites-enabled/treeway-api /etc/nginx/sites-enabled/treeway-web
   sudo cp ~/nginx-backup/<old treeway file> /etc/nginx/sites-enabled/
   sudo nginx -t && sudo systemctl reload nginx
   ```

The site is back as before within a minute.

## Part 3: Cloudflare settings that stay on (zone treeway.co.in, after Part 2)

| Where | Setting | Why |
|---|---|---|
| SSL/TLS → Edge Certificates | **Always Use HTTPS**: On | http visitors go to https at Cloudflare |
| SSL/TLS → Edge Certificates | **Minimum TLS Version**: 1.2 | old, weak encryption is refused |
| SSL/TLS → Edge Certificates | HSTS: leave **off** here | nginx already sends it; switching it on here too makes going back harder |
| Caching → Configuration | **Browser Cache TTL: Respect Existing Headers** | today Cloudflare tells phones to keep `sw.js` 4 hours (seen 8 Dec), so members get updates late |
| Caching → Cache Rules | "Bypass cache" for `/sw.js`, `/workbox-*.js`, `/index.html`, `/manifest.webmanifest` | see LAUNCH_CHECKLIST |
| DNS | every Treeway record **Proxied** (orange cloud) | a grey record shows the server IP; after Part 2 the server ignores everything that is not Cloudflare |
| DNS | add `api` → A → 94.136.187.26 → Proxied | `api.treeway.co.in` has no DNS record today (only for direct API use; the app does not need it) |
| Security → Bots | **Bot Fight Mode: Off** | it can stop the app's own background calls, and the free plan cannot exclude the app |
| Security → WAF → Rate limiting rules | name "Login limit". If the URI Path starts with `/api/v1/users/login` **or** `/api/v1/users/forgot-password`, then with the same IP, more than **30 requests in 10 seconds** → **Block** (the longest time the plan offers) | stops password-guessing bots. 30 leaves room for a hall full of members on one Wi-Fi. The app also locks each ID after 5 wrong tries |
| Security → WAF → Custom rules | name **"Attack: only India"**. If Country **does not equal** India, then **Block**. Save it and leave it **off** | the switch for an attack (below) |

Mail DNS records (SPF, DKIM, MX) stay **DNS only** (grey). See docs/STAGING_CHECKLIST.

## Event day

Day before:

- Do the release and "Purge Everything" the **day before**, never on the event day.
- Open the app once on a phone and check that login works.
- The protections in Part 3 are always on. Nothing extra needs to be switched on.

On the day, if an alarm mail "wrong logins" comes, or the site is slow and Cloudflare → Security → Events shows
many requests from outside India:

1. Turn on the rule **"Attack: only India"** (WAF → Custom rules → toggle).
   - Members in India are not touched.
   - While it is on, members abroad (for example in Dubai) cannot use the app. Tell them.
2. When the attack is over (Events goes quiet), turn the rule off again.

**Do not use "I'm Under Attack" mode.**

- It makes every request pass a browser check.
- The installed app opens its screens from the phone and only its background calls (login, wallet...) go out.
- Those calls cannot pass the check, so every member gets "network error" until it is turned off.
