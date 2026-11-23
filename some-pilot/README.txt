SoMe-maskinen — pilot 0.1.0
============================

Formål
------
Research, rettighedssikker videoproduktion med rigtige medier, obligatorisk ejergodkendelse, manuel/API-publicering, metrics og versionsstyret læring. Standardtilstand er DRY_RUN=true, PUBLISH_ENABLED=false og PAID_JOBS_ENABLED=false.

Lokal Docker-demo (uden konti eller API-nøgler)
-----------------------------------------------
Kør fra denne mappe:

  docker compose build
  docker compose run --rm --no-deps worker python -m app.cli migrate
  docker compose run --rm --no-deps worker python -m app.cli doctor
  docker compose run --rm --no-deps worker python -m app.cli research --demo --output /data/reports/demo
  docker compose run --rm --no-deps worker python -m app.cli demo --produce --media-plan /data/media-plans/real-demo/real-media-demo.json

En medieplan og dens lokale, rettighedsgodkendte videofiler skal ligge i samme mappe. `research/top10-legion-go2/real-media-demo.json` er et konkret eksempel med fem officielle udgiverklip. Kopier planen og klipmappen til /data/media-plans/real-demo når den køres i containeren. Første produktionskørsel henter faster-whisper small fra den officielle Hugging Face-modelkilde. Demovideoen er tydeligt mærket DEMO og stopper i AWAITING_OWNER. Output findes under data/versions.

Opret dashboard-ejer (brug et langt, unikt password; del det ikke i chat):

  Linux/macOS: export APP_ADMIN_PASSWORD='INDSÆT LOKALT STærKT PASSWORD'
  Windows PowerShell: $env:APP_ADMIN_PASSWORD='INDSÆT LOKALT STÆRKT PASSWORD'
  docker compose run --rm --no-deps -e APP_ADMIN_PASSWORD worker python -m app.cli init-user --username owner
  docker compose up -d

Åbn http://127.0.0.1:8000. På serveren bruges i stedet SSH-tunnel:

  ssh -N -L 8000:127.0.0.1:8000 -i ~/.ssh/some_pilot deploy@SERVER_IP

Konti og secrets
----------------
Kopiér aldrig .env eller secrets ind i Git. Lokalt bruges den hemmelighedsfrie .env.example. På serveren oprettes /opt/some/secrets/app.env manuelt med chmod 600 og ejer, som deployprocessen kan læse. compose.production.yaml peger på den fil. Direkte konto-/nøglebehov står samlet i ../OWNER_ACTIONS.md.

Claude er rutet med Sonnet til manuskripter/revision og Haiku til research/claimkontrol. Modellerne har separate DKK-tokenpriser. Standardbudgettet er 50 DKK/måned og 5 DKK/job. Paid jobs er slået fra, og kald blokeres før netværk uden API-nøgle og verificerede priser. Qwen-storyboardreview kræver desuden DASHSCOPE_API_KEY, QWEN_WORKSPACE_ID og separate verificerede tokenpriser. Qwen er ikke konfigureret som standard. Kokoro, Whisper og FFmpeg kræver ingen betalt AI API.

Reel medieproduktion — obligatorisk 80 %
------------------------------------------
Al ny produktion kræver `--media-plan`. Den gamle Pillow-slide-produktion er ikke standardgenvejen. Hver scene kan være:

- `real_video`: producentklip, generisk kontekstklip eller eget gameplay.
- `real_image`: et rigtigt foto med `static`, `zoom_in`, `zoom_out`, `pan_left` eller `pan_right`.
- `graphic`: en kort title card, som højst må fylde 20 % af den samlede tidslinje.

Mindst 80 % af varigheden skal være real_video/real_image. Planens `minimum_real_ratio` kan være højere, men aldrig lavere. Andelen måles pr. varighed, ikke pr. antal scener. `ai_generated=true` kan ikke bruges til at tælle AI-video som reel. Filsignatur, kildepath, videostream og source duration valideres. Hvert asset har kontekst, HTTPS source/policy URL, rettighedshaver, bevis, kreditering og aldersmetadata. Rettigheder og medieprocent skal være ALLOW før rendering og ved godkendelse.

Ikke-demo-produktion kræver også `editorial-packet.json` og alle syv `quality_dimensions`. Pakken valideres mod Content Bible 1.1-skemaet, skal være produktionsklar og matche lane. Mindst 85 point, friske inspected sources og hørbar reception for hvert featured game er obligatorisk. Ranking har samme 85-points-, freshness- og receptionsgate pr. scene. Evidensudløb kontrolleres igen ved dispatch. Research-eksemplet i `content/examples` er ikke et gyldigt produktionsinput.

`media_composition.json` dokumenterer procent, varighed, scenetyper og kontekst. Manifestet hasher dynamisk alle faktiske leveranceartifacts, herunder script, subtitles, voice report og eventuelle ElevenLabs narration/alignment/transcription-filer. Thumbnail vælges som et rent frame fra originalkilden uden undertekster/titeloverlay. Review-kort og detailvisning viser reel medieprocent; ældre formater markeres som ældre.

MobyGames og platformsgenbrug
-----------------------------
Hvert featured game skal have et `preparation`-objekt med en konkret HTTPS MobyGames-spilside, review score eller en eksplicit ikke-fundet-note, fun facts eller en ikke-fundet-note og dokumenterede `release_platforms`. Research skal være højst 168 timer gammel og platformsdokumentation højst 720 timer. Den konkrete MobyGames-side og udgivelseskilder skal være inspiceret; en botskontrol må ikke omgås, og manglende data må ikke opfindes.

Footage-mappen begrænser ikke genbrug. PS5-footage kan derfor bruges til PC, Switch 2 eller et generelt remake-opslag, men en specifik målplattform kræver dokumenteret udgivelse på netop den platform. Ranking angiver dette med `target_game_platform`; standard er `cross-platform`. Capture Bridge gemmer mappen som `footage_platform` og aldrig som bevis for spillets samlede udgivelsesplatforme.

Godkendt intro/outro
--------------------
Alle nye videoer i både den almindelige produktionspipeline og ranking-pipelinen får automatisk den ejergodkendte Pixel & Parameters-intro og -outro på 3,5 sekunder hver. YouTube bruger 1920×1080 (16:9), mens TikTok, Instagram Reels og Facebook bruger 1080×1920 (9:16). Animationen, de separate orange blokke, `GAMING CULTURE × AI`, `FOLLOW FOR MORE` og den dæmpede lyd kommer fra den fælles `app/pipeline/brand_ident.py`. Cachen invalideres ved ændret logo eller renderer. Ændringer kræver ny visuel ejergodkendelse; eksisterende videoer ændres ikke bagud.

CLI-kontrakt
------------
  python -m app.cli doctor
  python -m app.cli research --days 30 --output /data/reports
  python -m app.cli produce --topic-id ID --dry-run --media-plan /data/media-plans/PLAN.json
  python -m app.cli metrics --due
  python -m app.cli learn --weekly
  python -m app.cli backup --verify
  python -m app.cli pause --all

Yderligere sikre kommandoer: migrate, demo, approve, export, publish, restore, recover-jobs, init-user. `demo --produce` kræver også `--media-plan`. Mutationskommandoer skriver maskinlæsbare resultatfiler under data/results. Publicering kræver aktivt enablement, gyldig ejergodkendelse og understøttet adapter; ellers bruges ZIP-eksport med media_composition.

Review-center, godkendelse og publicering
-----------------------------------------
`/review` samler færdige opslag med video, thumbnail, titel, opslagstekst, hashtags, kilder, platform, konto og medieprocent. Platform forhånds vælges fra metadata, og konto-ID udfyldes fra integrationen. Ejeren kan godkende eller afvise med konkret kommentar. `revise_post` omskriver kun titel, caption og hashtags, genbruger video/lyd/visuals og kræver ny godkendelse. Selve afvisningen eller rettelsen publicerer aldrig noget.

Kun en autentificeret ejer kan godkende. Hele videoen skal bekræftes set. Alle fire destinationer er valgt som standard og kan fravælges. Godkendelsen binder SHA-256 for video/thumbnail samt tekst, links, destinationer, konto-ID'er, synlighed og tidspunkt. Enhver ændring kræver ny godkendelse. Godkendelse opretter automatisk ét idempotent publiceringsjob pr. destination med separat status/retry. PUBLISH_ENABLED=false, DRY_RUN=true og nødstop kontrolleres centralt før upload. Upload-timeout eller andet usikkert resultat giver RECONCILE_REQUIRED, ikke blind retry. Revisionsjobs er idempotente pr. afvisning, og afvisning opretter ingen publiceringsjobs.

Lærende hjerne
--------------
Systemet gemmer features før publicering og metrics efter ca. 1, 3, 7 og 28 dage. Ugentlig læring sammenligner kun samme platform/format og metricalder, viser median/spredning/sample size og bruger afdæmpede prioritetsmultiplikatorer. Ugentlig læring bruger én værdi pr. publicering (nærmeste snapshot omkring dag 7) og fem signaler: views, retention (averageViewPercentage), watch time pr. view, engagement (likes+comments+shares) pr. 1.000 views og netto-subscribers pr. 1.000 views. Hvert signal dæmpes med n/(n+5), kræver mindst to samples og begrænses til 0,75–1,25; signalerne kombineres med et vægtet geometrisk gennemsnit (`learning-signals-v1`: 0,30/0,25/0,20/0,15/0,10) over de signaler, der faktisk findes. Med kun views er resultatet identisk med den tidligere formel. Manuelle CSV-importer fra Meta/TikTok kan bruge aliaser som `follows`/`followers_gained`. Vægtene er redaktionelle valg, ikke kausale effekter. En hook sammenlignes kun med andre hooks i samme kohorte (platform, format og længdebucket); kohorter med kun én hook springes over og vises som `groups_without_comparable_hook`. Hook-multiplikatoren er et sample-vægtet geometrisk gennemsnit over alle kohorter, hvor hooken findes, i stedet for den sidst beregnede gruppe. Eksterne opslag er researchsignaler, ikke bevis eller produktionsmateriale. 80 % kendte formater / 20 % nye forsøg er standard. Demo og produktion har separate læringsmodeller; kun reel læring kan påvirke produktionsprompts. Der er ingen automatisk fine-tuning, kodeændring eller politikændring.

Backup og gendannelse
---------------------
`backup --verify` bruger SQLite Online Backup API, inkluderer godkendte outputs og kontrollerer ZIP, DB-integrity og filhashes. Uden BACKUP_KEY er lokal backup ukrypteret og ikke produktionsgodkendt. Generér en Fernet-nøgle lokalt og opbevar den separat; offsite upload er bevidst ikke konfigureret uden ejerens valg. Gendan altid til en tom separat mappe med `restore`; publishing og betalte jobs forbliver slået fra via miljøet.

Alt streames i stykker på højst 16 MB, så backup, verify, restore og offsite upload aldrig holder hele arkivet eller en hel video i hukommelsen. Den tidligere udgave blev OOM-dræbt i workeren (mem_limit 5 GB), da arkivet nåede ca. 1,3 GB; en backup på 1,3 GB bruger nu ca. 140 MB RAM.

Filformater i data/backups (`some-backup-<UTC-tid>.zip*`):
- `.zip.encc` (skrives siden 2026-11-18): chunked AES-256-GCM. Filen starter med `PPBKGCM1`, chunkstørrelse og et tilfældigt salt; filnøglen afledes med HKDF-SHA256 af BACKUP_KEY og saltet. Hver chunk er autentificeret med sit nummer og et slut-flag, så ombyttede, manglende, afkortede eller tilføjede data afvises. Filen er stort set lige så stor som zip-arkivet.
- `.zip.enc` (backups før 2026-11-18): ét Fernet-token over hele zip-filen (ca. 33 % større). Kan stadig verificeres og gendannes; den dekrypteres som stream, og HMAC kontrolleres.
- `.zip`: ukrypteret, kun uden BACKUP_KEY. Sendes aldrig offsite.

Begge krypterede formater bruger samme BACKUP_KEY (en Fernet-nøgle). `.zip.encc` kan ikke åbnes med et almindeligt værktøj: gendannelse på en ny maskine kræver denne kodebase (`app/pipeline/backup.py`) og nøglen, fx `python -m app.cli restore --input <backup> --target <tom mappe>`. Opbevar derfor nøglen sammen med adgang til repoet, ikke kun på serveren.

Zip'en skrives direkte ind i krypteringen (ingen ukrypteret kopi på disken) og får først sit endelige navn, når den er færdig, så en afbrudt kørsel aldrig efterlader en halv `some-backup-*`. Verify og restore dekrypterer til en midlertidig `.tmp-backup-*`-mappe ved siden af backuppen, ikke til containerens /tmp; mapper fra afbrudte kørsler slettes automatisk efter 24 timer. Planlæg ledig disk svarende til ca. to gange arkivets størrelse. Videoer og billeder lagres ukomprimeret i zip'en (de er allerede komprimeret).

Server
------
Produktionen kører Contabo Cloud VPS Plus 6 med Ubuntu 24.04, 6 vCPU, 12 GB RAM og 300 GB NVMe. Se scripts/deploy.sh og STATUS. Dashboardet bindes til loopback bag Caddy, og ejerens aktuelle IP skal være whitelistet.

Tests
-----
  docker compose build
  docker compose run --rm --no-deps worker pytest -q

Den aktuelle pakke har 272 tests (inkl. 46 Content Bible-kontrakttests). Aktuelle fakta genereres med `python -m app.cli status-report`. Testprotokol og faktiske resultater ligger i TEST_PROTOCOL.md og STATUS.txt. Eksterne integrationer er ikke erklæret verificerede, før relevante private uploads og metrics er gennemført på ejerens konti.

Gameplay-ranking (internetklip og ElevenLabs-voiceover)
------------------------------------------------------
Top-10-videoer bruger voiceover uden avatar. **Kokoro `af_bella` er afvist kreativt af ejeren og må ikke bruges til nye produktionsopslag.** Den tekniske provider findes kun til tidligere tests. Gaming bruger ElevenLabs `HfRP3cIhYLmeNHeTvkWK`; AI bruger `8CjmkufHc22WbMZEBHbm`. Den tekniske CLI-kontrakt er:

  python -m app.cli ranking --plan /research/plan.json --platform reels --mobile-style zoom --voice-provider elevenlabs --output /data/versions/NY-VERSION

`voice_assets.json` dokumenterer provider, teksthash, varighed, sample rate, filhash, voice/model, request-ID når det returneres, succesfulde kald og DKK-omkostning. Almindelig ikke-demo-produktion bruger `/with-timestamps`; alignment gemmes og danner SRT, mens Whisper kontrollerer udtalen. ElevenLabs kræver paid jobs, API-nøgle, voice-ID, rettighedsbekræftelse og dateret pris inden for budget. Korte live stemmeeksempler er verificeret; fulde produktionsvideoer afventer ejerens go.

Rankingplanen kræver ti unikke spil og officielle klip-/politik-URL'er, rettighedshaver, bevis, kreditering og claims. Den skriver 100 % reel mediedækning for de ti rigtige videoklip. Manglende eller ugyldige filer stopper produktionen. Platformvarianter er TikTok 9:16, Reels 9:16 og YouTube 16:9 med forskellige crops og thumbnails. Rigtige klipfiler og stemme-WAV er udelukket fra Git.

GeForce Now, Qwen og Wan
------------------------
GeForce Now er ikke konfigureret. NVIDIAs vilkår beskriver personlig, ikke-kommerciel brug, én session ad gangen og forbud mod botting. Der laves ingen skjult auto-gameplay. En senere optagelse skal være ejerstyret med OBS og kontrol af spillets politik. Se https://www.nvidia.com/en-us/geforce-now/terms-of-use/

Qwen-storyboardreview er implementeret, men ikke konfigureret eller eksternt verificeret. Qwen Vision: https://www.alibabacloud.com/help/en/model-studio/vision. Wan text-to-video er asynkron API: https://www.alibabacloud.com/help/en/model-studio/text-to-video-api-reference. Wan2.7 koster ifølge den officielle prisside $0,10/sekund ved 720P og $0,15/sekund ved 1080P: https://www.alibabacloud.com/help/en/model-studio/model-pricing. Betalte kald kræver separat pris- og budgetaccept, og AI-output tæller ikke som reel medieprocent.


Lokal OBS Capture Bridge
------------------------
OBS og FFmpeg behandler nye optagelser på Windows via `scripts/capture_bridge.py`. Konfigurationen ligger som `capture_bridge.example.json`; den faktiske lokale konfiguration og SSH-nøglen ligger uden for Git.

  python scripts/capture_bridge.py --config /path/capture_bridge.json --input /path/hades-run.mkv --game hades
  python scripts/capture_bridge.py --config /path/capture_bridge.json --watch --upload

Nye filer i `C:/Users/compu/Videos/SoMe-captures` overvåges rekursivt, ventes skriveferdige og konverteres til MP4 med kontaktark og `some-capture-v1` manifest. En spilmappe som `Monster Train 2/` vælger spilprofil. Platformmapper som `PS5` og `Switch 2` gemmes derimod som `footage_platform`, mens spillet genkendes i filnavnet. Et ukendt spil stopper med `unknown_game_profile` og bliver aldrig automatisk registreret som standardspillet. Output ligger i `SoMe-processed/<spil>/` og kan uploades via eksisterende SSH-forbindelse til `/opt/some/data/media-library/<spil>/`. Upload kan udelades ved at undlade `--upload`. Ingen optagelse publiceres automatisk, og rettigheds-/ejergodkendelse er stadig obligatorisk. Monster Train 2 kræver desuden kanalspecifikt bevis fra Devolvers officielle tilladelsesgenerator før produktion.

Grok, Gemini og Qwen CLI er lokale processer og kan ikke køre med computeren slukket. Et CLI-abonnement er ikke en cloud-API eller en videogenereringskontrakt. Separate Veo/Imagine API'er kræver egen nøgle, pris og rettighedsafklaring. ElevenLabs bruger den eksisterende paid-/pris-/rettighedsblokerede adapter og aktiveres først efter hemmelig nøgleopsætning og kontrol af abonnementet.


Nye kommandoer (forbedringsrunden 2026-11-13)
--------------------------------------------
  python -m app.cli ideas --next 10 [--lane gaming|ai|crossover]   # idérangering 80/20
  python -m app.cli prefill-packet --idea GI001                     # pakkeudkast uden fakta
  python -m app.cli experiment create --spec content/pilot/pilot-hook.json
  python -m app.cli experiment assign --id 1 --story <story_id>
  python -m app.cli experiment evaluate|list|stop|manual-result ...
  python -m app.cli scorecard                                       # hovedmål, guardrails, aktiv model
  python -m app.cli calibration                                     # kvalitetsscore mod resultater
  python -m app.cli timelog add --story <id> --step mobygames --minutes 30
  python -m app.cli timelog report
  python -m app.cli plan-derivatives --plan <plan.json>             # én plan pr. pakkevariant
  python -m app.cli comments | series | cost-report
  python -m app.cli status-report --tests-passed <N> --environment vps

Live-produktion: editorial-pakkens voiceovers er den låste narration. Claude skriver kun titel, caption og hook-type. 85-gaten bruger en blind uafhængig score. Godkendelsen binder teksten pr. platform og AI-mærket. Deploy: scripts/deploy.sh (tagget image, backup før migration, automatisk rollback), scripts/rollback.sh og scripts/deploy_staging.sh. Beslutninger: docs/decisions/.
