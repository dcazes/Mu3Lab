# Using Mu3Lab: what to expect

Mu3Lab gives you a collection of useful household apps on a computer you control. You can keep photos, files, recipes, paperwork, budgets, music and other personal information there, then reach them from your own devices. A shared home page helps you open the apps, see whether they are working and manage them. You can also use AI chat, including assistants that work with some of your apps.

This guide follows the full journey, from choosing a computer to recovering your information. For a shorter introduction, see the [README](../README.md). The [technical deep dive](architecture.md) explains the software behind it.

## Before deciding to install

**You are providing the computer and looking after it.** It must stay powered on, awake and connected whenever you want to use the apps from another device. A sleeping laptop or a power cut makes your home cloud unavailable. Applications may keep downloaded items available offline, but the Mu3Lab dashboard itself needs the server.

Mu3Lab is still being developed. Most routine work is guided, but setup can stop with an error that requires a terminal command or help from someone comfortable with Linux. It does not move all your information from existing services automatically. You still import your files, select photo albums, enter household records and set up phones inside the relevant apps.

You will need:

- A computer running Ubuntu 22.04 or newer, Debian 12 or newer, or a compatible Linux version the installer accepts. The current installer requires an **x86-64 processor**, the type used by many Intel and AMD computers. ARM computers, including Raspberry Pi models, are not currently accepted. This is not a normal Windows or Mac installer.
- A Linux account allowed to install software, and that account's password. Use your everyday account rather than signing in as the system administrator.
- An internet connection for setup, downloads, updates and any outside AI or web services you choose.
- A Tailscale account. Tailscale is the separate app that connects your approved devices privately. Review the account's terms and limits when signing up; Mu3Lab does not create or pay for the account.
- Space for the programs, your files, local backups and temporary copies during recovery. An app's displayed download size is not the total space your future library will use. Large photo libraries, games, audiobooks and local AI need substantially more space. There is no single memory or disk minimum that guarantees all the apps will run well together.
- Somewhere outside this computer to keep a backup copy and the recovery information. An external drive or another computer can serve this purpose; Mu3Lab does not arrange that copying for you.

A graphics card is optional. Supported NVIDIA cards can speed up some AI work if their drivers already work. Setup can add supporting software, but does not install the graphics driver itself. AMD acceleration is not fully automatic and is available only for some apps. Local AI can be slow without suitable hardware.

If this computer already runs other services, allow time for disruption: setup can install or upgrade Docker, the software that runs the apps, and change its settings and restart it. That can affect programs already using Docker. Setup also installs Tailscale, adds background services that continue after you log out, and may add the Bitwarden password-filling extension to supported browsers.

## 1. Download the project

Open the Linux **Terminal** application. It is the window where you paste commands and press Enter.

If Git, the program used to download Mu3Lab, is not installed, use:

```bash
sudo apt update
sudo apt install git curl tar coreutils
```

These preparation commands may ask for your computer password. Nothing appears while you type it; that is normal. Then run:

```bash
git clone https://github.com/dcazes/Mu3Lab.git
cd Mu3Lab
./install.sh
```

The first command creates a folder named `Mu3Lab` in your current folder. Keep it there after installation; Mu3Lab runs part of its software from this folder. Moving or deleting it can stop the dashboard and its background work.

Do not put `sudo` before `./install.sh`. The installer asks for the access it needs. Keep the terminal open while it works.

## 2. Give permission to install software

Setup asks for your computer password if Linux needs it. This allows system software to be installed. Mu3Lab does not save that password.

It first downloads its own setup tools, then checks the computer. If your Linux version or processor is unsupported, or another program occupies a connection it needs, setup stops and explains the problem. Resolve that message before trying again. These checks do not prove that the computer has enough capacity for every optional app.

## 3. Create your Mu3Lab account

For a new installation, enter your first name, email address and chosen password. The password must be at least 12 characters; setup asks you to repeat it and rejects using the email name in it. You must confirm that you have written it down safely.

This account becomes the first household administrator. The initial password also unlocks the password vault, called **Vaultwarden**. **Bitwarden** is the browser or phone app you use to view that vault and fill in saved passwords.

The dashboard sign-in and the vault are separate accounts even though setup gives them the same initial password. Do not assume that changing one changes the other. Keep track of both if you change either. Forgetting the vault password can leave its saved contents unrecoverable.

When resuming an existing installation, setup may ask for the existing vault login instead of creating another account. A rebuild from backups has a different path, described near the end of this guide.

## 4. Connect the server privately

Setup opens Tailscale's sign-in page. Sign in or create an account, then approve this computer. If the browser does not open, copy the address printed in the terminal into a browser and follow it. Setup continues when the connection is ready.

If Tailscale asks you to enable the private web-address feature, follow its displayed instructions. Account restrictions or an organization's Tailscale rules may require the person who manages that account to allow it.

You do not need to open your router to incoming internet traffic. However, knowing a Mu3Lab address is not enough to use it: each device must be connected through Tailscale and allowed to reach the server. Keep control of who can join that network.

## 5. Wait for the software to be prepared

Mu3Lab downloads and starts its password vault, shared sign-in and dashboard. The larger AI apps (**LibreChat** for chat among them) start downloading at the same time and carry on in the background after setup hands over to the dashboard. Most personal apps are optional and are installed later.

The time depends on your connection and computer; there is no fixed completion time. You can leave it working after answering the early questions, but must return for the final sign-in.

For Chrome, Chromium and Brave installations that setup recognizes, Mu3Lab adds Bitwarden and points it at your vault. You may see **“Managed by your organization”** in the browser because of the setting used to add it. Mu3Lab sets the extension and its vault address; this does not mean a workplace has taken over your browser. While that setting is present, the extension can be disabled but not removed normally. Restart the browser if it does not appear. Other browsers and other devices need manual extension setup.

If setup fails, read the message and keep the log location printed in the terminal. Return to the same Mu3Lab folder and run `./install.sh` again after addressing the problem. It checks completed work before continuing. Re-running it does not download a new version of the project automatically.

## 6. Sign in to finish installation

Setup opens, or prints, your private dashboard address. It normally ends with `:8446/`; keep the entire address, including that part, when copying or bookmarking it.

Sign in with the Mu3Lab email and password you chose. **The terminal waits until you sign in and the dashboard successfully loads.** A message saying it is waiting for your sign-in is not a frozen installer. If you left during downloads, this is the step that needs you to return.

Setup ends once the dashboard loads, even if the AI apps are still downloading. Home shows a **Setting up your AI apps** card with each app's progress, and you can start on the Get started steps meanwhile; chat becomes available when they finish. If one does not finish, Home says so and **Settings → System** has a button to try again. A successful dashboard sign-in does not mean you have already connected an AI provider, imported content or set up backups.

## 7. Finish the Home checklist

Home shows the next steps and remembers your progress across devices. Some items are detected automatically; others are yours to mark complete. Hiding or completing the checklist is not a backup check or a promise that every app has been configured.

### Set up password filling

Click the Bitwarden shield in the browser and sign in to the vault. If Mu3Lab added it, the server address is already filled in.

If you install Bitwarden yourself, choose **Self-hosted** on its sign-in screen, copy the vault address from Mu3Lab's instructions, save it, then sign in. Do not use the dashboard address or the ordinary Bitwarden website as your vault server.

Mu3Lab saves generated app logins automatically, but it can take a little time for them to appear and sync to your device. Check **Settings → Sign-in** if saving is stalled. A manual “save logins” action can ask for the vault password again, and for a two-step sign-in code if you enabled one. That password is used for the request, not saved for future use.

### Choose how AI should work

In **Settings → Chat & AI**, an administrator chooses the household's AI setup.

For an outside provider, follow a provider link, create an account there, complete its verification steps and copy the access key it gives you into Mu3Lab. An access key is a private code that lets Mu3Lab use your account. Mu3Lab checks the key before reporting the connection as working. It does not finish the provider's registration for you. Some providers require payment details or offer only a limited trial. Free allowances, availability and any charges are controlled by that provider; do not assume unlimited free use.

During setup, Mu3Lab measures this computer's memory and graphics card, leaves room for the apps you have installed (and the ones that use the graphics card), and suggests the largest reviewed local model that still fits. If you accept, it downloads after setup and chat answers on your computer first, with outside providers as a choice in chat for harder questions. If no local model fits, setup suggests connecting an outside provider instead. You can always change this in Settings, then Chat & AI.

In Settings, then Chat & AI, turn on **Local models**, **Outside providers** or both, under "Where chat runs":

- **Local models** answer privately on this server with the chat model you choose.
- **Outside providers** answer through the providers you connect. Messages and any app information included in a conversation may be sent to that company. Being on your private home cloud does not prevent that.

With both on, the one marked **First** answers in every app; use **Move up** to change the order. The second is a choice in chat's model menu, for example outside providers for a harder question. It never answers on its own when the first fails, so a private chat is never sent outside without someone choosing to. With only local models on, chat cannot answer if the local model stops working.

Each local model is marked **Runs well here**, **Slow here** or **Too big for this computer now**, judged against what your other apps need, and **Suggested** marks the best fit. **Try it** asks a downloaded model (or your outside providers) one test question and shows the answer and how fast it came. Models you stop using stay downloaded, so switching back is instant; **Remove** frees a model's disk space.

Turning outside providers off does not stop web searches, app downloads, map downloads or other apps' outside connections. Changing the model used to search documents can require processing the documents again; some installed research apps prevent that change.

### Install personal apps

Open **Apps → Add apps**, choose what you want, fill any required settings and review the installation plan. It shows downloads and space estimates. Programs can download together, while setup work is handled in order. Keep enough extra room for your content and backups.

You can leave the dashboard and return to see progress. An app may need a first visit, an account step or attention before it is usable. Open its page and follow its setup and device instructions. “Installed” does not mean your own files or records have been added.

## 8. Know what each optional app still needs from you

| App | What you get and what you still do |
| --- | --- |
| Immich | A photo and video library. Install its phone app if wanted, enter the private address, sign in, grant photo access and choose what to upload. Existing phone photos do not arrive just because the server app was installed. |
| Nextcloud | Files, calendars and contacts. Upload files and connect each computer or phone you want to sync. The Mu3Lab calendar connection is a separate choice, described below. |
| Paperless-ngx | Searchable paperwork. Import documents or arrange scanning. A phone client may ask you to create and paste a private access code from your Paperless profile. |
| Outline | A household wiki and notes. Create collections and documents and choose who can see them. |
| Mealie | Recipes and meal plans. Import or enter recipes and make your plans and lists. |
| Grocy | Pantry stock and household lists. Check the currency setting, then add products, storage locations and quantities. |
| Actual Budget | Budget planning. Open it to establish your account, then create or import a budget. Its chat connection asks for an “Actual server password” and “Budget Sync ID” (the identifier of the budget to use); Mu3Lab cannot fill these in automatically. If your sign-in setup does not provide the required password, that connector cannot be assumed to work. This is not a bank account connection or automatic import of financial records. |
| Baby Buddy | Shared baby-care tracking. Add the children and records you want to track. Admitted household users receive caregiver access; do not treat it as a separate private diary for each person. Phone apps can require the app's “Add a Device” step. |
| Beaver Habits | A private habit list for each person. Add your habits and tick them off yourself. |
| go2rtc | The front-door camera's live view on Home, for administrators. It is not listed in Apps: add the **Front door** widget on Home (or open **Settings → Home devices**), enter the camera's address on the home network and a camera login (switch on RTSP in the camera's own app first), and Mu3Lab installs go2rtc by itself. It starts when someone presses Watch and stops two minutes after the last viewer leaves. Nothing is recorded. |
| HomeBox | One inventory for the whole household: what you own, where it is kept, and its photos, receipts, warranties and manuals. Everyone in the household is added automatically, so their first sign-in opens the same inventory. Print QR labels from an item's page; scanning one with a phone on the tailnet opens the item. Attachments are backed up. |
| Wallos | A private list of each person's subscriptions and recurring bills: what they cost each month and when each renews. Add a subscription with its price and billing cycle. New accounts use the household's currency (set in Wallos's settings in Mu3Lab); each person can change theirs in Wallos. |
| n8n | Automations between apps and outside services; administrators only. n8n has its own login, which Mu3Lab created and saved to your vault. Webhook and form addresses work from any device on the tailnet without the Mu3Lab sign-in, so give every Webhook node **Header Auth** or **Basic Auth** (and forms a password). Nothing is reachable from the internet. Workflows can call other Mu3Lab apps with those apps' own keys. Run history is kept for two weeks. |
| AdventureLog | Travel journals and planning. Add places, trips and collections. |
| Dawarich | Location history. Select a map region, connect a supported location-recording phone app and grant the phone permissions it needs. Map data downloads separately; the catalog estimates roughly 15 GB for Canada's map index and warns first setup can take up to an hour. Larger regions need more. History recording is not enabled on your phone automatically. |
| Navidrome | Music streaming. Supply your music; with Nextcloud installed, use the shared Music folder. Otherwise copy music into `/srv/mu3lab/data/navidrome/music` on the server, getting help with folder access if needed. Browser sign-in is automatic, but music phone apps use the separate Navidrome login saved in your vault. The music library is included in backups. |
| Audiobookshelf | Audiobooks and podcasts. Add your books to the shared **Audiobooks** folder in Nextcloud (or `/srv/mu3lab/media/audiobooks` on the server), one folder per book, and manage podcast subscriptions in the app. Nextcloud shows the library itself, not a copy, so new books appear in Audiobookshelf on their own. Books and downloaded podcasts are in Mu3Lab backups. The catalog provides an Android client and a browser option for iPhone; use the current device instructions. |
| RomM | A library and player for game files you supply. Copy your files into `/srv/mu3lab/media/roms`, one folder per system, then scan the library in RomM. Optional cover-art and achievements services need their own accounts or access keys. Games are not provided. Game files are **not** backed up; saved progress and app data are. Not every system plays in every browser. |
| qBittorrent | Downloads torrents and magnet links; administrators only. Pick a category and the finished files land in Music, Audiobooks, Podcasts or Roms; anything without one goes to the Downloads folder, which everyone sees in Nextcloud. It never downloads program files (.exe, .scr, .lnk and the like). Torrents in the sonarr and radarr categories belong to those apps, which file them. Torrents use this computer's own internet connection unless you switch on **Send torrent traffic through a VPN** in its settings and fill in your VPN provider's details (Gluetun is used). Finished downloads are backed up with the media libraries; unfinished pieces are not. Download only what you have the right to share. |
| Jellyfin | The household's films and shows. TVs, phones and browsers use the home address at home. Away from home, connect the computer to the tailnet and open Jellyfin from Mu3Lab in a browser: sign in to Mu3Lab, then to Jellyfin (Bitwarden fills it in). The Jellyfin apps for TVs and phones work at home only. |
| Seerr | Ask for films and shows, at home only. Sign in with your Jellyfin login (Bitwarden fills it in), search, and tap **Request**. Administrators' requests start at once; everyone else's wait for an administrator to approve them in Seerr. Needs Jellyfin, and Radarr for films and Sonarr for shows. |
| Sonarr, Radarr and Prowlarr | Automatic downloads for Jellyfin; administrators only. Add the torrent sites you trust in **Prowlarr** (tag a site `flaresolverr` if Prowlarr says Cloudflare blocks it); Sonarr and Radarr get them within minutes. Sonarr fetches new episodes of the shows you follow and Radarr the films you add or that Seerr sends, in 1080p (or 4K, 720p or DVD when that is all there is), refusing cam recordings, fakes far too small for their quality and anything holding a program. They check for new releases every two hours. A film or episode you delete is not downloaded again; to stop following a whole show, remove it in Sonarr. Download only what you have the right to share. |
| SurfSense | A research workspace with one library shared by the whole household: everyone sees the same sources and chats. The Mu3Lab sign-in is the only login. It answers with the household chat model. Adding sources from the web uses SurfSense's own online service, which stays off until you allow it in SurfSense's Settings › Network. |
| Firecrawl | Web-page reading tools for AI. It has no normal personal-app screen to open. It can use substantial memory while working. |
| Speech | Local speech recognition and spoken answers. Wait for its downloads, choose a voice and allow microphone access in chat. While it runs, chat's microphone and read-aloud buttons use it; a device that used the browser's own voice before may need **External** chosen once in chat's **Settings → Speech**. It has no standalone screen. Without this app, browser voice behavior can differ and should not be assumed to use the server's private speech service. |
| Kopia backups | Scheduled backups on this computer. Install it, choose a schedule, save the recovery sheet and arrange your own off-computer copy. Details below. |

Apps discussed in planning documents, but absent from Add apps, are not currently available to install through Mu3Lab.

## 9. Connect phones and other computers

On each device, install Tailscale, join the same private network with an authorized account, and connect. Open your saved Mu3Lab dashboard address and sign in. A household Mu3Lab invitation does not automatically give the device Tailscale access.

For each app you want on that device, open its Mu3Lab page's device instructions. They provide the relevant download link, server address and sometimes a square code to scan. Some apps use the browser; others use a separate phone app. Some clients are community projects rather than official apps and may have their own limits or costs.

Enter the exact app address provided, including any number at the end. You may need to approve a browser sign-in, copy a device code, grant photo or microphone permissions, or use a separate saved login. A link or square code alone does not complete every client's setup.

Adding the dashboard to a phone's home screen makes it easier to open. It does not make the server work offline. Tailscale normally needs to be connected when syncing or reaching the apps away from home.

### Add a second computer to run apps

A second computer can run some apps, for example movies and shows on a computer with a big drive. It needs a 64-bit Intel or AMD processor and Ubuntu 22.04 or newer, or Debian 12 or newer. Keep it on the same home network as the first one, preferably by network cable: the cable is what lets Mu3Lab wake it later. Every Mu3Lab administrator controls that computer's apps.

1. On the first computer, open **Settings → Machines** and choose **Add a machine**, then **Get the command**.
2. On the new computer, open **Terminal**, paste the command and press Enter. It downloads the same Mu3Lab version and joins it to your home with a one-time code. It may ask for that computer's password.
3. Back on the first computer, the dialog shows what it found. Give the computer a name and an icon.
4. Choose how it runs: **Always on**, or **Sleeps when idle** to save power (it then needs waking, below).

The code expires after a short while; choose **New code** if it does. To move an app onto the new computer, open the app and choose **Move**.

### Let Mu3Lab wake a computer

A sleeping or switched-off computer can be woken by a message over the network, but only if the computer allows it. Mu3Lab checks this for you and shows a switch under **Waking over the network** on the computer's page in **Settings → Machines**.

1. Turn the computer on with its power button.
2. If the switch says the computer's settings must allow it: restart the computer and open its startup settings, the screen before the system starts (usually by pressing Del or F2 straight away). Turn on the option for waking from the network and turn off the deep power-saving option, then save and restart.
3. If the page asks for a one-time permission, open **Terminal** on that computer, go to its Mu3Lab folder and run `./install.sh` again.
4. Turn on **Wake by network cable**, or **Wake by Wi-Fi** if that is all it has.

Wi-Fi can wake a sleeping computer but not one that is switched off, so a computer woken only by Wi-Fi is put to sleep instead of being shut down.

<details><summary>What the startup settings call these options</summary>

Waking from the network is usually called **Wake on LAN**, **Power On by PCI-E** or **Resume by LAN**. The deep power-saving option is usually called **ErP** or **EuP**; while it is on, the network card has no power when the computer is off.

</details>

## 10. Invite your household

An administrator opens **Settings → People**, adds a person's name and email, and selects member or administrator. Mu3Lab shows an invitation link for you to send; it does not send the message for you. The link works once and has an expiry time. The recipient opens it on an authorized device, signs in, and chooses a password in Authentik's **Settings → Change password**.

Members can use household apps and their own calendar. Administrators can install and remove apps, manage people, configure AI and access backup administration. Only give administrator access to someone you trust with the server and its information.

A new person's password vault needs its own account with the matching email. Do not assume the household invitation created it. Follow the sign-in/vault setup shown for that person; generated logins are saved once the matching vault account is available.

Apps have their own sharing rules. Some provide separate private information; others are shared household tools. Chat assistants are available to household members too, and may use shared app access that reaches more than the person's own private records. Review that before inviting someone.

Deactivating someone starts removal of the access Mu3Lab manages. Previously downloaded files, an offline password-vault copy and access codes issued directly by another app are not all erased by this action. Review those apps and Tailscale access as well when removing someone from the household.

### Share files with people outside the household

Nextcloud's own share links point at your private tailnet address, so people outside it can't open them. Use **Sharing** in the dashboard's sidebar instead:

1. **Once, an administrator connects Tailscale** under **Settings → People → Sharing outside the household**: create an OAuth client in Tailscale's trust credentials with the scopes shown and paste its ID and secret. Mu3Lab then checks that people you share with can reach only Nextcloud, and shows the access rule to add if they can reach more.
2. **Once per outside person, an administrator adds them**: **Add person**, their name and how long (1, 7 or 30 days, or no end date), then **Open this server in Tailscale → Share… → Copy share link**. Mu3Lab finds the link by itself. Tailscale lets only a person's own key create share links, so this one click stays manual.
3. **Anyone in the household sends files**: **Share files**, tick files or folders from your Nextcloud, pick the person, and send the message Mu3Lab writes by text, email or chat (**Send…** on a phone opens its share menu). A folder can also collect files: they upload into it without seeing what's inside.

The first message includes the one-time Tailscale steps: accept the invite with an account they already use, or sign in with Google, Apple, Microsoft or GitHub, and install the Tailscale app. A work-only Tailscale account may not be allowed to accept; they add a personal account in the app instead. After that, every link opens while Tailscale is on, at full speed, with no size limit.

When their time is up (checked every hour), or when an administrator removes them, Mu3Lab withdraws their Tailscale access and stops every link sent to them. Removing a household member stops the links they sent. Administrators see how many links each outside person has, not the file names.

## 11. Use chat, calendars and voice

**Apps:** click an app to open it. The **⋯** on its corner shows its details, with Start and Stop, and the row of buttons at the top shows only the apps that need you, have an update or are stopped. The apps that work behind the scenes are in **AI & system** at the bottom. An app's own page has its updates and backups.

**Settings:** the front page shows how everything is now; search it, or click a row. On a phone, Settings is under your picture at the top.

**Home:** Home has pages of widgets. The ready-made ones (**Today**, **Household**, **Media**, and **Computers** for administrators) fill themselves from the apps you have until you change them. **Add** shows every widget as it would look: choose one, its size and its settings. A widget's **⋯** menu changes its size and settings, refreshes it, moves it to another page or removes it, with **Undo** if you change your mind. **Arrange** is for moving: drag a widget, or pull its corner for a size of your own, then **Done**. A phone keeps its own order: choose Arrange there and drag widgets by their handles.

Each widget says how old its figures are. Home opens on the figures from last time and refreshes only what is out of date. These figures, private ones too, stay in that browser until you choose **Log out**, so log out on a device other people use. With several computers, each widget names the one it runs on, and ready-made pages group them by computer. While a computer sleeps its widgets keep their last figures, and its heading has the button to wake it.

**Ask** answers quick questions about the household's apps right there; anything about your own data in an app goes on in **Chat** (Continue in Chat copies your question). Weather comes from Open-Meteo and stock prices from Yahoo Finance; the server fetches them, so only the town's coordinates and the ticker symbols leave the house, and prices may be delayed. The **Thermostat** widget shows the temperature to everyone and lets administrators change it, once an administrator pairs the thermostat under **Settings → Home devices** with the HomeKit code it shows (a HomeKit thermostat can be in one home at a time, so not also in Apple Home).

**Chat:** ask the main Mu3Lab assistant, and it uses the right app's assistant for you, or select an app assistant yourself. Only apps with a working connection have useful app tools. An administrator controls those tools under **Settings → Chat & AI → Apps in chat**, which links to **ContextForge**, the tool-management app. **Before an app tool changes anything, chat stops and shows a card: approve it or reject it.** This is enforced, not just promised, and it also works when the main assistant uses an app's assistant. Looking things up needs no card. **Always allow** on a card covers that one tool for the rest of that chat; tools that delete, remove or merge things ask every time. A tool Mu3Lab doesn't know to be a look-up asks too. A card waits for a day. Turn off tools you do not want it to use. The largest changes, such as deleting a recipe or a bank transaction, start switched off on a new connection. In shared apps, household members' chat only looks things up unless an administrator allows changes under **Settings → People**. In private apps, such as Wallos and Seerr, chat acts as you, on your own account: a film you ask for in chat is your request and waits for approval as usual. The assistants for Sonarr, Radarr and n8n are for administrators; n8n's opens only workflows you set to **Available in MCP** in n8n. Check important results in the app itself; AI answers can be wrong.

**Web search in chat:** install **SearXNG** and the main assistant can look things up on the web. Without **Firecrawl** it sees only each result's title and a short preview; with it, it reads the pages. Your search words go to outside search engines, without your name or an account.

**Memory in chat:** say "remember that…" and the main assistant keeps it for your later chats; say "forget…" to remove it. It saves nothing unless you ask. Each person's memories are their own, and are sent with their messages to the AI model that answers, including an outside provider if you use one. See or delete them under **Memories** in chat's side panel, or switch them off in chat's **Settings → Data & Privacy → Reference saved memories**. Text that looks like a password, PIN, key or card number is refused, but that check can miss some: keep secrets in Bitwarden.

**Calendar:** you can create and edit personal events in Mu3Lab before installing Nextcloud. Those events appear in Mu3Lab on your connected devices, but do not automatically appear in your phone's calendar app. To use Nextcloud, install and open it, then use **Connect calendar** in the Calendar settings, approve the new browser page and choose the calendar to display. Use the offered sync action to send locally kept events; if the same event changed in both places, choose which version to keep. Disconnecting tries to keep a local copy. If Nextcloud is unavailable, the connection can still be removed without copying its events or confirming that its access code was withdrawn; those events remain in Nextcloud. Check that your events are present before relying on the disconnected calendar. A temporary connection failure is not permission to assume that all recent events have synced.

**Voice assistant:** with LiveKit installed, open **Talk** and speak. It knows who you are from your Mu3Lab sign-in. When you ask about an app ("what's on my calendar tomorrow?"), it hands you to that app's assistant, which uses your own access, exactly like chat, and hands you back when you are done. Before it adds, changes or deletes anything it says what it will do and waits for you to say yes; this check is enforced, not just promised, and each yes allows one change. An administrator chooses which app assistants voice may use under **Settings → Voice assistant**.

**Voice on another device or program:** after Speech is installed, **Settings → Voice key** lets you create your own private access code. Copy it when shown; it is shown only once. Enter it and the displayed address in a compatible program, following that program's setup. Keep it private, and replace or remove it if lost. This does not automatically configure a microphone or another home-automation product.

### Bring in photos and files from Google or Dropbox

**Settings → Bring in photos & files** brings your own data over. Mu3Lab never signs in to Google or Dropbox: you make an export there, and it brings the export into your apps here.

- **Google Photos → Immich:** make a Google Takeout of Google Photos only, as .zip files. It keeps each photo's date, place and albums, and everything lands in your own Immich library. Sign in to Immich once first.
- **Google Drive or Dropbox → Nextcloud:** make a Google Takeout of Drive, or download everything from Dropbox, as .zip files. The files arrive in a new folder, Imported, in your Nextcloud, with their folders as they were.

Put the zip files in your Nextcloud (or upload them on that page), choose them, and press Import. A large export takes hours; the page shows how it goes, and Mu3Lab tells you (in the bell, and on your phone if notifications are on) when it is done. Delete the zip files afterwards to free the space. Each import is yours alone: nobody else's files are read, and nothing lands in anyone else's library.

## 12. Protect your information

Install **Kopia backups** from Apps → Add apps to get scheduled backups. In **Settings → Backups**, choose a schedule: off, every six or twelve hours, daily or weekly. The default is Sunday at 03:30 in the server's local time. Confirm that the server clock and time zone are correct.

Apps keep running while they are backed up. Just before each app's backup, Mu3Lab takes a consistent copy of its databases, and the backup saves that copy rather than the database files being written to. While an app shows **Backing up…**, starting, stopping, updating or restoring it waits until the backup is done. A busy app may be skipped and reported. If the server was off, the backup service can catch up when it returns. Check the backup status rather than assuming that a missed or skipped run succeeded.

Backups include Mu3Lab's settings and passwords needed for recovery, the supported core apps, and included personal-app data. They also include the audiobook, podcast and game libraries in `/srv/mu3lab/media`, as one backup of their own, so restoring an app never rolls its library back. Downloaded AI and speech models, certain downloaded map data, and caches the apps rebuild by themselves are excluded and fetched or rebuilt again.

Open the **recovery sheet**, save or print it, and keep it away from the server. Its backup password is different from your sign-in password. A copy is also saved to administrator vaults, but a vault available only on the failed server will not help after that server is lost.

The encrypted backup folder starts as `/srv/mu3lab/backups/kopia`, **on the same drive as your data**. If the computer has a second internal drive formatted as ext4 and mounted when it starts (for example in `/etc/fstab`), choose it under **Backup drive** in **Settings → Backups** and press **Move backups**. Backups pause while Mu3Lab copies them, compares every file, and checks each backup in the new place; only then is the old copy removed. If that drive is later missing, Home says so and nothing is backed up until it is back: Mu3Lab never starts a new, empty backup in its place. Backups moved to another drive are kept when Mu3Lab is uninstalled. App programs, AI models, maps, Immich's thumbnails and converted videos, and Nextcloud's trash are never backed up: they can be downloaded or made again, or were thrown away. After restoring Immich, open **Administration → Jobs** in it and run **Generate Thumbnails** and **Transcode Videos** for what is missing. Under **Media libraries** in **Settings → Backups** you can also leave out films and shows you can download again. A second drive in the same computer still does not protect against losing the computer. With a second computer, choose it under **Second copy** in **Settings → Backups**: after each backup, Kopia copies all of them there and Mu3Lab checks that the copy opens. It follows the schedule under **When**. The backups of apps on the other computer are kept on the home computer already, so with the copy either computer can be lost. It waits while the other computer is off, and never replaces a good copy when a check of the backups failed. Both computers are usually in one home, so a fire or theft can still take both. The recovery sheet alone contains no backup data; a copied backup folder without its password cannot be opened.

### Drives and shared folders

**Settings → Storage** (administrators) lists this computer's drives and the folders people see in Nextcloud. Each top-level folder on another drive (formatted ext4, xfs or btrfs, and mounted when the computer starts) can be shared, as can folders made with **New folder** (on the main drive they live in `/srv/mu3lab/shared`). Press **Choose people** to give everyone, or each person, **No access**, **View** or **Edit**. View lets someone open, download and make share links; Edit also lets them add, change and delete files. The same choices are under each person in **Settings → People → Shared folders**. Nothing is copied: Nextcloud shows each folder where it already is, so it takes no extra space, and changing who sees a folder keeps share links made from it working.

The media libraries (Movies, Shows, Audiobooks and the others) are listed too: everyone can edit them until you change it, except **Add torrents**, which only administrators see. The **Backups** folder shows the encrypted backups read-only (administrators by default), so they can be downloaded or synced to another device as an off-site copy; nobody can change or delete them from Nextcloud or the desktop, and Kopia's own page remains where backups are browsed and restored. Folders on other drives are not part of Mu3Lab's backups.

The computer's own desktop login can always open these folders, and files either side adds stay usable by the other. Windows-formatted drives (NTFS, exFAT) are not offered. When a new drive appears, Home says so. If a drive with shared folders is unplugged, Home says so and those folders show as unavailable in Nextcloud until it is back; Nextcloud keeps working and never saves into the empty spot left behind. The first time a drive is used, Nextcloud restarts once (a minute or two) to reach it.

### Moving a big library to another drive

Under **Where your libraries are**, Settings → Storage lists the big libraries: Immich's photos and videos, Nextcloud's people's files, Navidrome's music and each media library, with the drive each is on, its size and the apps that use it. **Move** copies one to another drive and compares every file of the copy with the original while its apps keep working (a large library takes hours), stops those apps for a few minutes to copy and check the last changes, and then starts the apps again from the new drive. If anything fails, nothing is switched and the library stays where it was. The old copy is kept, listed under the library, for two weeks and until the library is backed up again. **Delete old copy** removes it sooner. A library on another drive is still backed up as before, under the same name. If that drive is missing when the computer starts, the apps that use the library stay stopped and Home says so, rather than starting with an empty library; connect the drive and start them again.

Older backups are eventually removed according to the backup service's retention rules: the newest ten, plus daily, weekly and monthly history. They are not an unlimited permanent archive. Backup checks can find some damage but do not replace verifying that you can recover what matters to you.

## 13. Updates, interruptions and recovery

**App updates:** an administrator applies the approved version offered on the app's page. Mu3Lab downloads it, stops the app, backs up its data, then starts the new version. That pre-update backup happens even without the scheduled backup app, but is not a replacement for regular full backups. If startup fails, Mu3Lab attempts to restore the previous version and data. Leave time for downtime, and check the app afterwards. **Update all** downloads several apps' new versions at once and updates unrelated apps side by side; **Cancel updates** stops any that are still waiting or downloading, without changing those apps. After a Mu3Lab update, an app may offer **Mu3Lab's changes to how it is set up** instead of a new version: the app keeps its version and gets Mu3Lab's newer setup the same safe way.

**Mu3Lab updates:** use **Settings → Updates & power** when available. Automatic updates require an eligible release installation without local edits. A development copy, or an update needing computer-administrator permission, requires updating the project in the terminal and running `./install.sh`. Follow the displayed instructions; simply re-running the installer uses the source already on disk. The dashboard restarts during a platform update. Installed optional apps keep their versions until you update them separately.

**Restore one app:** on its Backups card, choose **Restore**, select the saved copy and type the requested app name. Restoring replaces the app's current information with that older copy, so later changes can be lost. It may restore the older app version too. Extra free disk space is needed while the saved copy is unpacked beside the current one. Mu3Lab stops the app for the change and attempts to put the original data back if the restore fails.

**An interrupted update or restore:** after a power loss, Mu3Lab may deliberately stop and ask for a recovery choice. Follow **Put my original data back**, **Undo update**, or **Keep new version** when offered. Do not expect every interrupted action to continue unattended. If recovery itself fails, keep the files and error details for diagnosis rather than repeatedly deleting or reinstalling.

**A lost computer:** obtain the copied backup folder and recovery sheet. Download Mu3Lab onto a compatible replacement computer and run `./install.sh --restore` from its folder. Supply the copied backup folder's location and backup password, and check the code shown against the sheet. Setup also needs administrator permission and Tailscale approval. It restores the saved accounts; sign in with your old account instead of creating a new one. Media libraries come back with the rest. Reconnect devices if addresses changed, and check apps, calendars and AI connections. Some authorizations must be renewed. A rebuild uses the available backups, so different apps can return to different saved times.

If that rebuild is interrupted, use `./install.sh --restore` again with the same backup source. Do not start an ordinary fresh install over the partially restored information. If setup refuses because files changed or it cannot establish what is safe to replace, preserve the files and seek technical help. The [recovery reference](backup-recovery.md) covers manual recovery.

## 14. Everyday checks and common surprises

Home shows whether apps need attention and how much memory and disk the server is using. Status is checked periodically, so a recently started or stopped app can take time to update. “Status may be out of date” means the dashboard cannot confirm the current situation; it is not a success message.

**Starting and stopping several apps:** administrators can press **Select** next to **Your apps** on Home, tap apps to highlight them (or **Select all** for a group), then **Start**, **Stop** or **Restart** them together. Some apps need others to work: SurfSense needs LiteLLM, which needs Ollama and FreeLLMAPI. Starting an app whose helpers are stopped lists them; they start first, and you can tap one to leave it stopped. Stopping an app that running apps need lists those apps, which stop too unless you tap them, and offers to stop helpers that nothing else running uses any more, which frees memory.

| What you see | What to do |
| --- | --- |
| The dashboard will not open | Check that the server is awake and connected, Tailscale is connected on your device, and you copied the whole address. |
| Setup is waiting for a dashboard login | Open its printed address, sign in and let Home finish loading. |
| An app asks for another password | Read that app's instructions and check Bitwarden. Some apps and phone clients have their own login. |
| Chat opens but cannot answer | Check the selected local model or provider connection in Settings → Chat & AI. Installation alone does not provide an outside account. |
| An app assistant is missing or cannot work | Check that the app and its chat connection are running and the tools are enabled. Open LibreChat once and wait for the next hourly check. |
| You need an app's address or port | Administrators: **Settings → Updates & power → Ports** lists every installed app's ports, grouped like the Apps page, with the port inside its container. The top of the page shows the address to put in front of each kind: tailnet, home network, or local port (the server itself only). |
| A phone is not uploading photos or recording locations | Check the phone app's server address, sign-in, selected content, permissions and Tailscale connection. |
| Disk space is low | Home warns administrators when a drive Mu3Lab uses has under 10% (or 20 GB) free. There is no clean-up to run: Mu3Lab does it by itself every day, on every computer that is on. It removes old app versions, files left over from building apps and downloads of features it no longer has. The copy a move leaves behind goes two weeks after the move, once the data is backed up again from its new place, with that backup on another computer than the data. Data of an app Mu3Lab stopped offering goes 30 days after an alert says so, only if a backup holds it; choose **Keep** under the disk chart to keep it. **Settings → Updates & power → Memory and disk** shows each drive as its own chart, since free space on one can't be used by the other: the main drive, plus the backup drive once backups are moved there; an app with data on that drive shows it under its size ("77.2 GB on Storage"). Account for your library and backups as well as programs; recovery needs spare room. |
| A job fails | Open its details, read the suggested next step and save the error before retrying. A retry is not proof that the earlier action made no changes. |

## 15. Removing an app or removing everything

Removing one app in the dashboard offers data choices. Keeping data lets a later reinstall reuse it; deleting data removes that app's owned stored information. Shared folders and the large media libraries have different handling. Read the confirmation rather than assuming that every related file disappears. Removing an app is not the same as erasing all its old backups.

To see what full removal would do, open Terminal in the Mu3Lab folder and run:

```bash
./uninstall.sh --dry-run
```

To actually remove Mu3Lab, run `./uninstall.sh` and type `DELETE` when asked. **Full removal deletes all of `/srv/mu3lab`: app files, accounts, the vault, local backups and media libraries.** Copy anything you want to keep to another location first. Media preserved during an individual app removal is not preserved by this full-removal script.

The `--everything` option also removes Docker and everything stored in it, including unrelated programs, as well as Tailscale and NVIDIA container support. It is a much broader removal. The script keeps the project source folder, system Python and graphics drivers. It removes Mu3Lab's browser-extension setting; restart the browser to complete that change.
