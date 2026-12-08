# Hardverapró figyelő (felhőben fut, VS Code nélkül)

30 percenként a GitHub szervere futtatja, nem a te géped. Te csak egyszer állítod be (kb. 10 perc, kattintgatás),
utána a telefonodra jön az értesítés, ha jó dealt talál.

## Mit csinál?

1. Átnézi a beállított Hardverapró-kereséseket (iPhone, iPad, Apple Watch, PS5, videókártya).
2. A címből felismeri a pontos modellt (pl. `iPhone 15 Pro 256GB`).
3. **Modellenként piaci mediánt számol**: az elmúlt 14 nap összes látott hirdetéséből (az eltűntek, vagyis valószínűleg elkeltek is beleszámítanak).
   A kirívó árakat (a medián fele alatti / másfélszerese feletti) kiszűri.
4. Ha egy hirdetés legalább 10%-kal a medián alatt van, **megnyitja**, és ellenőrzi:
   - nincs-e a leírásban **törött, repedt, hibás, iCloud, zárolt, letiltható, blokkolt, kártyafüggő, részletre, alkatrésznek** (a "nem letiltható", "törésmentes", "iCloud mentes" nem tiltja ki),
   - az **eladó pozitív/negatív értékelései**,
   - az **átvételi módok** (személyes, Foxpost, GLS, MPL, csomagautomata, futár).
5. Csak ha mindez rendben van, értesít. Például:

```
🔥 Jó deal – iPhone 15 Pro 256GB
Apple iPhone 15 Pro 256GB fekete, 98% akku
💰 199 000 Ft  |  medián: 230 000 Ft  (−13%, 15 hirdetés alapján)
⭐ Eladó: 87 pozitív / 1 negatív
📦 Átvétel: személyes átvétel, Foxpost, GLS
https://hardverapro.hu/...
```

A 45%-nál is olcsóbb hirdetésre `⚠️ Gyanúsan olcsó` jelzést tesz (ott jellemzően csalás vagy zárolt készülék van).
Az árcsökkenést is figyeli: ha egy már jelzett hirdetés ára még 5%-ot esik, újra szól.

> Fontos: ez **kért ár**, nem tényleges eladási ár. Az első napokban a medián kevesebb adatból számolódik, később pontosabb lesz.

## Beüzemelés (VS Code nélkül, csak böngészőben)

**1. GitHub-fiók és repo.** Regisztrálj a github.com-on (ingyenes), majd *New repository*. Neve tetszőleges (pl. `figyelo`).
   - *Public* repóban az Actions korlátlanul ingyenes, de a config és a látott hirdetések mások számára is láthatók (a titkos adataid nem).
   - *Private* repóban havi ingyenes perckeret van (ellenőrizd a GitHub aktuális számait), ott a 30 perces futás még belefér.

**2. Fájlok feltöltése.** A repóban *Add file → Upload files*, húzd be ezeket: `hardverapro_watcher.py`, `config.yaml`, `requirements.txt`, `state.json`. *Commit changes.*

**3. Az ütemező fájl.** *Add file → Create new file*. A névmezőbe pontosan ezt írd: `.github/workflows/watch.yml`
   (a törtvonalaknál automatikusan mappák jönnek létre). Másold bele a `watch.yml` tartalmát. *Commit changes.*

**4. Értesítés a telefonra.** Telepítsd az **ntfy** appot (iOS/Android, ingyenes), és iratkozz fel egy kitalált témára,
   pl. `almas-deal-x7k29q` (bárki olvashatja, aki ismeri a nevet, ezért legyen kitalálhatatlan).
   Repo → *Settings → Secrets and variables → Actions → New repository secret*: név `NTFY_TOPIC`, érték a kitalált téma.
   (Telegramot is használhatsz: `TELEGRAM_BOT_TOKEN` és `TELEGRAM_CHAT_ID` secretekkel.)

**5. Jogosultság.** *Settings → Actions → General → Workflow permissions → Read and write permissions → Save.*

**6. Próbafuttatás (kötelező!).** *Actions* fül → `hardverapro-figyelo` → *Run workflow* → mode: **diagnose**.
   Nyisd meg a lefutott futást, a "Futtatás" lépés naplóját. Ebből látszik, hogy a program **jól olvassa-e a Hardverapró oldalait**
   (hány hirdetést talál, felismeri-e a modelleket, kiolvassa-e az eladó értékelését és az átvételi módokat).
   Ha valami nem stimmel, másold be a naplót a Claude-nak, és kijavítja.

**7. Élesítés.** Ha a diagnose rendben van, vagy hagyd az ütemezésre (30 percenként magától fut), vagy *Run workflow → run*.
   Az első éles futás már küldhet értesítést a pillanatnyi jó dealekről.

## Finomhangolás

Minden a `config.yaml`-ban van (GitHubon a fájlra kattintva, a ceruza ikonnal szerkeszthető): deal-küszöb, minimum értékelésszám,
kötelező átvételi mód (`require_pickup_any: ["személyes", "foxpost"]`), plusz kizáró szavak, kategóriák és keresőlinkek.
Új keresés: másolj egy `- name: ...` blokkot, és írd át. Elérhető modell-felismerők: `iphone`, `ipad`, `watch`, `ps5`, `gpu`.

## Tudnivalók, korlátok

- **Nincs élesben kipróbálva a valódi Hardveraprón**: a program mock-oldalakon, mintacímeken működik, és az oldalszerkezetet nem fix szelektorokra, hanem heurisztikára építi.
  Éppen ezért van a diagnose-lépés. Az eladói értékelés kiolvasása a legkényesebb pont: ha nem sikerül, az értesítésben "nem olvasható ki" áll, és nem tiltja ki a hirdetést (kivéve `require_rating: true`).
- **Blokkolás kockázata**: egyes oldalak a felhőszolgáltatók IP-címeit tiltják. Ha a diagnose `HTTP 403/429`-et mutat, ugyanez a program otthoni gépen/Raspberry Pi-n (`python hardverapro_watcher.py --loop`) még működhet.
- **Szabályok**: nézd át a Hardverapró felhasználási feltételeit az automatikus lekérdezésről. A program lassan, szünetekkel kérdez, de a döntés és a felelősség a tiéd. Csak személyes használatra futtasd.
- A tárhely nélküli címek (pl. „iPhone 15 Pro eladó”) nem értékelhetők, ezeket kihagyja.
- A GitHub az ütemezett futásokat késleltetheti, és ha hónapokig nincs a repóban aktivitás, leállíthatja. Ilyenkor az Actions fülön újra lehet indítani.
