# Stage 2 · Plan wykonania i przydział agentów

**Pierwszy cel techniczny:** odtworzyć zarejestrowany kontekst strefy, przekazać go przez prawdziwy graf i uzyskać poprawny `ZoneProposal`. **Drugi cel:** podczas celowo powolnej decyzji nadal odbierać zegar symulacji, potwierdzenia i weto. Dopiero te dwa wyniki uzasadniają podłączenie wszystkich czterech typów agentów i rezerwację GPU na długie przebiegi.

Podstawą jest `main` przy `315cfc5be6bfaa99eac1266fa9715e69dd39bb2c`. Publiczne gałęzie `feat-plan` i `feat-deterministic-model` także sprawdzono. Druga ma to samo drzewo plików co wskazany `main`. Projekt opisuje P0–P7 jako zaimplementowane. To przegląd kodu i przygotowanie pracy. Wyniki testów i pomiarów należy wpisać przy odbiorze poszczególnych punktów. [Kod bazowy](https://github.com/Golonka-Ma/automated-factory-fire-safety/tree/315cfc5be6bfaa99eac1266fa9715e69dd39bb2c)

Numeracja CP0–CP16 odsyła do dostarczonego szkicu. W sprawdzonych gałęziach brakuje przywołanych tam kart `docs/tasks/P8.md`–`P10.md` i pliku `CLAUDE.md`. Kryteria dostępne w repo są w §11, szczegóły w §7 i §9. Właściciel zatwierdził RTX 5070 i oba modele Qwen 13 grudnia 2026 (D34/D35). Do CP0 pozostaje sprawdzenie parametrów stanowiska. D36–D38 dotyczą dalszych zmian i pomiarów. [Plan repozytorium](../PLAN.md) · [Oryginalny szkic z zachowaną numeracją](stage2plan.md)

## Stan wdrożenia · 13 grudnia 2026

Pierwszy przyrost obejmuje graf decyzji strefy, model Ollamy, prompt, konfigurację i wejście przez `bench replay --agent zone --engine langgraph`. Replay przekazuje do grafu kontekst zapisany w logu i zapisuje osobne wyniki kolejnych prób. Kod pierwszego testu z Qwenem i testów grafu z kontrolowanymi odpowiedziami HTTP jest w repo. [Polecenia i wariant 3B](../../README.md#5-first-stage-2-zone-decision)

| Sprawdzenie | Wynik |
|---|---|
| Regresja wybranych funkcji Stage 1 | W czystym `315cfc5` i kopii po zmianach wykonano bezpośrednio 8 funkcji testowych (pakiet, konfiguracja, identyfikatory i filtry). Wszystkie przeszły. |
| Deterministyczne reguły | Na obu kopiach wykonano 16 przypadków maszyny i 16 strefy. Dla każdej strefy sprawdzono stan, komendy i guardy. Testy domenowe wykonano bez uruchamiania MQTT, z niedostępnym generatorem UUID zastąpionym pustym modułem. Żaden przypadek go nie wywołał. |
| Replay na syntetycznych zapisach | Przy użyciu rzeczywistego CLI i decydera deterministycznego 3/3 wybrane decyzje z S2 zgodziły się z referencją. Sprawdzono kolejność filtrów scenariusza, zmian i limitu. W tej próbie wyłączono adapter MQTT i generowanie UUID. |
| Konfiguracja, prompt i renderer | Sprawdzono oba tagi, zmienne środowiskowe, odrzucanie błędnych ustawień, zachowanie wartości 50,04 i zmianę SHA-256 po zmianie reguły. |
| Testy jednostkowe na CPU | 391 testów zaliczonych w środowisku z `uv.lock`, w tym testy grafu ze sterowanymi odpowiedziami modelu. |
| Integracja i rzeczywiste modele | Do wykonania na RTX 5070: pełna seria z brokerem, decyzje Qwen 7B i 3B oraz replay S1. |

Przy odbiorze uruchom [skrypt PowerShell](../../Sprawdz-Stage2.ps1) z katalogu projektu. Przed włączeniem LangGraph w zamkniętej pętli pozostaje test opóźnionej decyzji z odbiorem MQTT i ponowną walidacją stanu.

## 1. Start i decyzje właściciela

| Decyzja | Zalecenie dla tego projektu | Dowód zamknięcia |
|---|---|---|
| OPEN-6 · Gdzie pracuje Ollama? | Właściciel ma **GeForce RTX 5070**. Rekomendowany host to ten komputer z Ollamą korzystającą z NVIDIA. Na Windowsie wybierz natywną Ollamę, bench na hoście i Mosquitto w Dockerze. Na Linuksie również można użyć Ollamy na hoście. Bench łączy się z `http://localhost:11434`. Wariant runtime w Docker Desktop wymaga osobnego sprawdzenia dostępu do `http://host.docker.internal:11434`. | Odczytaj rzeczywisty wariant karty, VRAM, OS i sterownik, zapisz wersję Ollamy. W trakcie załadowania modelu z docelowym kontekstem odczytaj `ollama ps` i zapisz podział GPU/CPU. Profil ROCm ze szkicu dotyczy osobnego wariantu AMD. |
| OPEN-7 · Jakie modele porównujemy? | `qwen2.5:7b-instruct-q4_K_M` jako model główny oraz `qwen2.5:3b-instruct-q4_K_M` jako porównanie. Ta sama rodzina, kwantyzacja, prompty, kontekst i karta. Uruchamiaj po jednym modelu, pierwszy szybki test środowiska wykonaj na 3B. | Lista modeli zatwierdzona. Sprawdź lokalne tagi i digest przez `/api/tags`. Na CP4 sprawdź JSON i narzędzia rzeczywistym wywołaniem dla każdego modelu. |

**Dlaczego RTX 5070.** Ollama oficjalnie wymienia tę kartę. Wersja desktopowa ma 12 GB VRAM, a faktyczną pamięć wersji laptopowej sprawdź na stanowisku. Pliki modeli w Q4_K_M mają ok. 4,7 GB (7B) i 1,9 GB (3B). Pamięć kontekstu i bufory zwiększają całkowite zużycie. Zacznij od repozytoryjnego `num_ctx=8192` i jednego wywołania naraz. Jeśli pojawi się częściowe przeniesienie modelu na CPU, sprawdź, czy tylko jeden model jest załadowany. Zmianę długości kontekstu sprawdź na najdłuższym rzeczywistym wejściu i zastosuj identycznie dla obu modeli. O wyborze tempa rozstrzyga pomiar CP13. [Obsługiwane GPU](https://docs.ollama.com/gpu) · [Windows](https://docs.ollama.com/windows) · [NVIDIA RTX 5070](https://www.nvidia.com/en-us/geforce/graphics-cards/50-series/rtx-5070-family/) · [Warianty laptopowe](https://www.nvidia.com/en-us/geforce/laptops/compare/) · [Tagi i rozmiary Qwen](https://ollama.com/library/qwen2.5/tags)

**Próba na komputerze z RTX-em.** Poniższe polecenia PowerShell sprawdzają oba modele przy ustawieniach startowych projektu. Wykonaj je tam, gdzie jest karta. Odczyt `100% GPU` w kolumnie PROCESSOR oznacza pełne załadowanie modelu do VRAM. Pomiar poprawności decyzji odbywa się w CP4–5. [Znaczenie wyniku i parametr num_ctx](https://docs.ollama.com/faq)

```powershell
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv
ollama --version
$baseUrl = 'http://localhost:11434'
$models = @('qwen2.5:3b-instruct-q4_K_M', 'qwen2.5:7b-instruct-q4_K_M')
foreach ($tag in $models) {
    ollama pull $tag
    $body = @{
        model = $tag
        prompt = 'Reply OK.'
        stream = $false
        keep_alive = '5m'
        options = @{ num_ctx = 8192; num_predict = 16 }
    } | ConvertTo-Json -Depth 4
    Invoke-RestMethod "$baseUrl/api/generate" -Method Post -ContentType 'application/json' -Body $body
    ollama ps
    ollama stop $tag
}
(Invoke-RestMethod "$baseUrl/api/tags").models | Select-Object name, digest
```

Koordynator zapisał oba wybory jako D34 i D35 w §13.1. Jeżeli właściciel ma osobne karty faz lub archiwum logów bazowych, należy je porównać z planem. W czasie oczekiwania na CP0 można potwierdzić stan Stage 1, przygotować dane i uzgodnić kontrakty między agentami.

**Start z czystego checkoutu.** Najpierw uruchom bazę jednostkową w Pythonie 3.12+ i zachowaj liczbę testów, błędów oraz pominięć.

```sh
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pytest -m "not integration and not llm" -rs
```

`runs/` oraz `results/` są ignorowane przez Git. Do krótkiego replay potrzebne są JSONL z kontekstami, odpowiadające im `.meta.json` i poprawne ścieżki w `runs.txt`. Jeśli nie ma danych, uruchom sam broker na stanowisku testowym i odtwórz dwa krótkie przebiegi. Wybierz świeżą nazwę serii, jeśli `det-smoke` już istnieje. Na tym brokerze bench uruchomi własny symulator, recorder i runtime. [Instrukcja uruchomienia Stage 1](../../README.md)

```sh
docker compose up -d mosquitto
uv run python -m firesafety.bench run --scenarios S1,S2 --seeds 1 --engine deterministic --speed 10 --batch det-smoke
uv run python -m firesafety.bench replay --runs results/det-smoke --agent zone --engine deterministic
```

## 2. Zespół i kontrakty

Główna sesja Codex pełni rolę **koordynatora**. Przydziela jeden punkt kontrolny naraz każdemu agentowi, integruje wspólne pliki i prowadzi rejestr decyzji. Jednocześnie mogą pracować trzy osoby lub trzy profile Codex. Nazwy `machine`, `zone`, `factory` i `fire_support` oznaczają cztery typy agentów działających *wewnątrz symulacji*.

| Profil Codex | Pierwsze zlecenie po CP0 | Co przekazuje pozostałym |
|---|---|---|
| `stage2_runtime` | CP1, następnie graf ze skryptowanym modelem i test odbioru MQTT podczas powolnej decyzji. Właściciel konfiguracji, zależności, grafu, adapterów, shella oraz rejestru runtime. | Konstruktor decydera dla runtime i replay, jawna opcja wyłączenia narzędzi, semantyka timeoutu i błędów oraz przykład poprawnego `LlmTraceInfo`. |
| `stage2_domena` | Wydziel konstruktory z dwóch istniejących plików testowych. Zbuduj po 5–8 nazwanych kontekstów na typ agenta. Właściciel rendererów, promptów i oceny MUST. | Wspólne przykłady, `load_prompt(agent_type, rules) → (tekst, sha256)`, cztery renderery oraz funkcja oceniająca obowiązki dla kontekstu i propozycji. |
| `stage2_bench` | Zbuduj filtr próbek na dwóch logach syntetycznych z przeplatanymi agentami. Przygotuj dane `det-smoke` i test zapisu replay dla dwóch modeli. Właściciel CLI, runnera, metryk i raportu. | Lista kontekstów strefy do CP5, definicje mianowników, kontrakt CSV oraz później manifest i źródła liczb dla CP13–16. |

**Zasady integracji.** Agent domeny i agent pomiarów mogą rozwinąć swoje testy równolegle z CP1–2. Zmiany w `pyproject.toml`, schemacie konfiguracji i fabryce składa agent runtime po uzgodnieniu potrzeb z pozostałymi. Koordynator integruje dokumentację wspólną, sprawdza aktualny SHA i po każdej fali uruchamia testy połączonych zmian. Używa osobnych gałęzi/worktree przy równoległych edycjach wspólnych plików. Na jednym brokerze i jednej karcie GPU przydziela dany przebieg jednemu wykonawcy. Handoff zawiera SHA, zmienione pliki, przykład wejścia/wyjścia, uruchomione komendy, wynik i powody pominięć.

## 3. Kolejność wykonania i kryteria odbioru

| Faza | Praca i zależności | Co pozwala przejść dalej |
|---|---|---|
| **CP1–3 · P8** | Runtime pinuje zgodne wersje LangGraph/LangChain/Ollama, dodaje `LlmConfig`, nadpisania env, lockfile, profil Compose i instalację extra w wariancie obrazu runtime. Buduje graf, dwa narzędzia czytające `MemoryView`, skryptowany model i pojedynczy semafor. Domena dostarcza konteksty i cztery renderery. | Stage 1 działa bez extra. W środowisku z extra wykonano dziewięć testów grafu ze szkicu, również naprawę, limit rund, timeout i konkurencję. Dowód działania promptów z zainstalowanego pakietu po CP7. |
| **CP4–5 · odbiór P8** | Runtime i bench łączą pionowo strefę, tymczasowy prompt i CLI replay. Rzeczywista Ollama na potwierdzonym hoście. Narzędzia włączone i wyłączone w smoke, wyłączone w replay. | Poprawny `ZoneProposal` w rzeczywistym smoke i potwierdzony obieg wywołania narzędzia w próbie do tego przeznaczonej. Replay strefy S1 przetwarza do 20 próbek po filtrze zmian. Podać faktyczne N, poprawne propozycje, błędy i latency. |
| **CP6–7 · P9, równolegle po dostarczeniu kontekstów CP3** | Domena implementuje `mandatory_actions`, `violations` i cztery pliki promptów. Pokrywa dokładne warunki §7.5, granice progów, stan incydentu i zakres uprawnień. Prompty używają progów z konfiguracji i nazw dostępnych w pamięci danego shella. | Obowiązek spełniony, pominięty i nieaktywny mają osobne testy. Zero naruszeń dla deterministycznych przypadków wzorcowych oraz S1/S2, seed 1. Zmiana progu zmienia SHA-256 wypełnionego promptu. |
| **CP8–9 · P9** | Po P8 i CP6–7 runtime podłącza cztery adaptery. Testowy provider `oracle` przechodzi ten sam graf z odpowiedziami istniejących decyderów deterministycznych. Bench dodaje metadane do przebiegów i rozlicza błędy, tokeny, rundy, retries i MUST. | Test wolnej decyzji opisany poniżej przechodzi. Oracle przy narzędziach włączonych wykonuje `get_events`. S1/S2, seed 1, speed 20 z MQTT przechodzą oczekiwane zdarzenia, bez odrzuceń i błędów. Ślady rzeczywistych wywołań oracle zawierają metadane i co najmniej jedną rundę narzędzi. |
| **CP10–11 · próba z modelem** | Domena i bench uruchamiają przypadki wzorcowe z narzędziami i bez oraz próbki S1/S2 do 30 na typ. Runtime prowadzi krótki closed loop S1, seed 1, speed 1. | ≥95% poprawnych schematowo propozycji w replay każdego badanego typu i modelu. Osobno raportować błędy, odrzucenia guardów, MUST i zgodność. W testach wzorcowych sprawdzić guardy na poprawnych propozycjach. Closed loop kończy się, a ślady pokazują czas oczekiwania i liczbę scalonych wyzwoleń. Po zmianie promptu powtórzyć pomiar z nowym hashem. |
| **CP12 · narzędzie P10** | Bench może przygotować raport na syntetycznych seriach po ustaleniu kolumn CP9. | `bench report --compare` zestawia dane dwóch serii, odmawia włączenia `oracle`, wskazuje źródło każdej liczby i nie nadpisuje replay innego modelu. |
| **CP13 · kalibracja** | Na docelowym sprzęcie każdy wybrany model przechodzi S1 i S2, seed 1, przy `SIM_SPEED=0.2`, z narzędziami. | W `results/latency/summary.md` zapisać N, p50 i p95 per typ i model. Dla porównywanych modeli wybrać wspólne tempo spełniające `p95_wall_s × SIM_SPEED ≤ 2 s` także dla najwolniejszej zmierzonej grupy. Jeśli brak wywołań typu, zebrać dodatkowy jawnie oznaczony pomiar. Zapisać D38. |
| **CP14 · odbiór P9** | Pełna regresja Stage 1, sprawdzenie MUST na pełnym baseline, każdy z sześciu scenariuszy w closed loop z LangGraph, pełny replay dla czterech typów. | Zero naruszeń MUST dla baseline. Każdy zaplanowany przebieg dobiega końca. ≥95% poprawnych propozycji dla każdej pary typ/model. Gdy model nie osiągnie progu, wykazać niezaliczoną parę i wynik. Niespełnione cele scenariusza stanowią osobny wynik badania. |
| **CP15–16 · odbiór P10** | Zamrozić SHA, prompty, digesty i konfigurację. Wykonać `det-final` dla seedów 1–10 przy speed 10, każdą serię LLM dla seedów 1–5 przy tempie z CP13. Pełny replay każdego modelu i typu na `det-final`. | S0, S1, S2, S2-veto, S3, S4 dają 60 przebiegów deterministycznych i 30 na model. `results/comparison.md`, `runs.csv`, replay CSV, logi i manifest pozwalają odtworzyć wiersze raportu. Osobne serie dla opcjonalnych ablacji G5 i bez narzędzi. |

## 4. Trzy ryzyka, które zmieniają plan

**1. Długa decyzja może zatrzymać odbiór MQTT.** Obecnie `_read_loop` czeka na dispatch, dispatch na handler, a handler na decyzję. Strefa i fabryka sprawdzają propozycję na kontekście sprzed `await`. Przed pierwszym obiegiem oracle zatrzymaj stub na `asyncio.Event`. Tą samą ścieżką odbioru dostarcz kolejne ticki, ACK i wyzwolenia. Potwierdź aktualizację stanu przed zwolnieniem stubu, maksymalnie jedną aktywną decyzję na instancję i obsługę ostatniego oczekującego sygnału. Sprawdź osobno zmianę incydentu, weto, reset, zmianę `run_id` oraz zamknięcie. Powracający wynik musi przejść aktualne guardy. Test ma wykazać brak komendy ze starego przebiegu, poprawny czas zastosowania i zachowany kontekst wejściowy dla replay. Szybki oracle sam tego nie sprawdzi. [Odbiornik MQTT](../../src/firesafety/common/mqtt.py) · [Shell decyzji](../../src/firesafety/agents/decision/shell.py) · [Strefa](../../src/firesafety/agents/decision/zone.py) · [Fabryka](../../src/firesafety/agents/decision/factory.py)

**2. Znaczenie progów musi przetrwać renderowanie.** Przy progu H₂ `> 50` wartości `50.00` i `50.04` prowadzą do różnych obowiązków. Renderer z jednym miejscem po przecinku ukryłby tę różnicę. Test powinien zachować tę informację również przy granicach czasowych. Obowiązki MUST oceniamy na pierwotnej propozycji, guardy przy zastosowaniu. Twarde G5 pozostaje domyślnie wyłączone zgodnie z D18. Minimalna liczba potwierdzeń jest teraz stałą w dwóch modułach. Uzgodnić jedno źródło z zachowaniem zachowania Stage 1. W przypadku swobodnego opisu FireSupport porównać pięć wymaganych grup faktów z kontekstem i ręcznie ocenić próbki parafraz. Zapisać, co potrafi wykryć automatyczny test. [Reguły](../../config/rules.yaml) · [Guardy](../../src/firesafety/agents/decision/guards.py) · [Decyder strefy](../../src/firesafety/agents/decision/deterministic/zone.py)

**3. Replay może dać mylny wynik albo nadpisać poprzedni eksperyment.** Aktualny CLI zwraca `1` przy każdej niezgodności z referencją, a nazwa pliku zawiera tylko typ agenta i silnik. Zapisać status wykonania, poprawność schematu i zgodność oddzielnie. Ważność to liczba poprawnych propozycji podzielona przez liczbę wszystkich podjętych decyzji, z timeoutem i wyczerpaniem prób w mianowniku. N=0 oznacza brak pomiaru. Filtrować najpierw scenariusz, potem pierwszą decyzję i zmiany w parze `(run_id, agent_id)`, na końcu limit. Zapewnić próbki z S2 dla FireSupport. Do nazwy lub katalogu wyjściowego dodać tożsamość modelu, promptu i próbki. Starsze logi muszą pozostać czytelne. [CLI](../../src/firesafety/bench/__main__.py) · [Replay](../../src/firesafety/bench/replay.py)

## 5. Pomiary i koszt

- **Dwa środowiska T0.** W czystym środowisku deterministycznym sprawdź niezależność od LangGraph. W środowisku LLM użyj `uv run --extra llm pytest -m "not integration and not llm" -rs` i sprawdź, czy testy grafu naprawdę się wykonały. T1 z brokerem wybiera `integration and not slow and not llm`, T2 z modelem `llm and not slow`. Dla T3 rozdziel `slow and not llm` i `slow and llm`, aby uniknąć dwukrotnego uruchomienia tych samych wielogodzinnych testów. Skip z powodu braku GPU/modelu, brokera lub logów wymaga ponowienia na przygotowanym stanowisku.
- **Źródła liczb.** Dla przebiegu utrwal `run_id`, scenariusz, seed, silnik, provider, tag i digest modelu, SHA promptów, commit, efektywną konfigurację, tempo i status procesów. Potwierdź końcowy zegar symulacji oraz poprawne zakończenie runtime i recordera. Raport ma pokazywać realizację `must` i `must_not`, czasy akcji, fałszywe akcje/h w S0, naruszenia MUST, guardy, gaszenie poniżej progu potwierdzeń, błędy, tokens/retries/rundy i przykładowe uzasadnienia z S1/S2. Wskaż identyfikatory źródłowych śladów. Dla jakości decyzyjnej porównaj także pokrywające się seedy 1–5.
- **Opóźnienia.** Licz p50/p95 z pojedynczych decyzji w closed loop, wraz z czasem kolejki. Odróżnij wywołania modelu od deterministycznego skrótu `calm`. Zestaw `wall_ms`, różnicę `sim_time_applied − sim_time_triggered`, `SIM_SPEED` i współczynnik `1/SIM_SPEED`. Obecny shell pamięta ostatni oczekujący trigger. Pomiar liczby scaleń wymaga licznika. Agregacja kwantyli wymaga próbek źródłowych. [Obecne metryki](../../src/firesafety/bench/metrics.py)
- **Budżet stanowiska.** Sześć scenariuszy to 5760 s symulacji na seed. Przy przykładowym `SIM_SPEED=0.33` pięć seedów zajmuje ok. 24,2 h na model, czyli ok. 48,5 h na dwa modele w samym CP15. Deterministyczne 10 seedów przy speed 10 to kolejne ok. 1,6 h. CP13 przy speed 0.2 to ok. 80 minut na model dla S1/S2. Do tych wartości dolicz narzut, CP14 i replay. Czas replay wyznacz z liczby rzeczywistych śladów i średniego czasu próby. Zmiana liczby seedów, limitowanie częstości decyzji lub adaptacyjne tempo zmieniają warunki porównania i wymagają osobnej decyzji.
- **Wznowienie.** Istniejący `bench run --batch` dopisuje przebiegi. Przed ponowieniem sprawdź kompletność i klucz scenariusz/seed/model/konfiguracja. Test pełnego baseline odtwarza katalog `results/det-baseline`. Uruchom go w odrębnym checkoutcie albo zachowaj dotychczasowe artefakty przed testem. Nazwy serii finalnych trzymaj oddzielnie od roboczych. [Runner](../../src/firesafety/bench/runner.py) · [Test pełnej serii](../../tests/integration/test_bench_batch.py)

## 6. Polecenie startowe do Codex

Archiwum zawiera ten plan, pierwotny szkic i trzy projektowe profile w `.codex/agents/`. Rozpakuj zawartość w katalogu głównym checkoutu, obok `pyproject.toml`. Na początku sprawdź, czy Codex widzi trzy role po nazwach. W razie pracy bez profili ich pole `developer_instructions` stanowi gotowe zlecenie dla osobnego agenta. [Format profili Codex](https://developers.openai.com/codex/subagents/)

> Prowadź Stage 2 według docs/stage2/PLAN-WYKONANIA.md. Użyj trzech subagentów: stage2_runtime, stage2_domena i stage2_bench. Zacznij od aktualnego commitu, regresji Stage 1 oraz deterministycznych danych S1/S2. Stanowisko właściciela ma RTX 5070. Na tym stanowisku sprawdź OS, VRAM i przydział GPU. Użyj zatwierdzonej pary Qwen2.5 7B/3B Q4_K_M. Po zamknięciu CP0 przydziel pierwsze trzy zlecenia z tabeli. Zintegruj najpierw pionową ścieżkę strefy i test wolnej decyzji. Rozliczaj oddzielnie wykonane testy, błędy, pominięcia i jakość modelu. Przed rozpoczęciem serii końcowych przedstaw zmierzone p95, wybrane tempo oraz czas zajęcia hosta.
