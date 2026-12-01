LEAKSIO DISCORD BOTO PALEIDIMAS HOSTINGE

1. Ikelk siuos failus i privatu GitHub repository:
   bot.py, requirements.txt, railway.json, .gitignore
   (README_LT.txt gali likti kaip instrukcija).

2. Railway sukurk nauja projekta ir pasirink Deploy from GitHub Repo.
   Pasirink savo repository.

3. Railway projekto Variables skiltyje sukurk:
   DISCORD_TOKEN = tavo Discord boto tokenas

   Niekada nedek tokeno i GitHub, screenshotus ar viesus kanalus.
   Jei tokenas jau buvo paviesintas, Discord Developer Portal ji regeneruok.

4. Discord Developer Portal -> tavo aplikacija -> Bot:
   ijunk SERVER MEMBERS INTENT ir MESSAGE CONTENT INTENT.
   Botui serveryje suteik reikalingas teises: View Channels, Send Messages,
   Read Message History, Manage Messages, Moderate Members, Ban Members,
   Manage Channels ir Embed Links.

5. Railway paleis komanda: python bot.py
   Logs skiltyje turi matytis "Prisijungta kaip ...".

SVARBU APIE DUOMENIS:
Botas saugo nustatymus config.json, o serveriu/ticketu duomenis data.json.
Daugelyje hostingu vietinis disko turinys gali buti laikinas. Kad duomenys
nepradingtu po redeploy, prijunk persistent volume ir naudok pastovu kelia
arba perkelk saugykla i duomenu baze. Railway nemokamumas ir kreditai
priklauso nuo tuo metu galiojancio plano; 24/7 veikimas gali kainuoti.

PASTABA:
Pirma paleidima ir komandu sinchronizavima patikrink Railway Logs.
Po paleidimo Discord serveryje naudok /setup, tada /ticket_panel.
