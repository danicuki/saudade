# Embedded First-Name Gender Table: Sources and Licenses

Saudade ships a small static table of first names under `src/contacts/namedata/` (`names.tsv.gz`
and `sources.json`, ~1 MB combined) used by `src/contacts/gender.py` to estimate a contact's
likely gender offline, on the user's own computer, with zero network requests and no language
model required.

The table stores only aggregated statistical counts from public censuses and civil registries:
normalized single-word given name (`identity.norm_name`), country code (`BR`, `US`, `ES`, `IT`,
`FR`, `DE`, `GB`), female share in permille (`0..1000`, rounded toward `500` so names below the
95% threshold never round into a one-sided answer), and order of magnitude of the underlying
count (`round(10 * log10(count))`).

`tools/build_names_data.py` is a developer-only script that fetches and validates these public
files outside the git tree and compiles `src/contacts/namedata/`.

---

## Included Sources and Attribution

### 1. Brazil (`BR`) — IBGE Demographic Census 2010 / Brasil.IO
- **Publisher:** Instituto Brasileiro de Geografia e Estatística (IBGE, *Censo Demográfico 2010*), extracted and published by the Brasil.IO project (*Gênero dos Nomes*).
- **Origin page:** <https://brasil.io/dataset/genero-nomes/nomes/>
- **Download URL:** <https://data.brasil.io/dataset/genero-nomes/nomes.csv.gz>
- **License:** **Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)**.
- **Attribution:** *Source: IBGE / Censo Demográfico 2010, data processed and published by Brasil.IO, <https://brasil.io/dataset/genero-nomes/nomes/> (CC BY-SA 4.0).*

### 2. United States (`US`) — Social Security Administration Baby Names
- **Publisher:** United States Social Security Administration (SSA), *Baby Names from Social Security Card Applications* (1880–present; names with at least 5 occurrences per year).
- **Origin page:** <https://www.ssa.gov/oact/babynames/> (mirrored verbatim at <https://github.com/hackerb9/ssa-baby-names>).
- **License:** **United States Federal Government Public Domain (17 U.S.C. § 105) / CC0 1.0 Universal** (listed under CC0 1.0 on Data.gov).
- **Attribution:** *Source: U.S. Social Security Administration.*

### 3. Spain (`ES`) — Instituto Nacional de Estadística (INE)
- **Publisher:** Instituto Nacional de Estadística (INE España), *Apellidos y nombres más frecuentes — Frecuencias de nombres* (resident population census, names with national frequency ≥ 20 by sex).
- **Origin page:** <https://www.ine.es/dyngs/INEbase/es/operacion.htm?c=Estadistica_C&cid=1254736177009&idp=1254734710990>
- **Download URL:** <https://www.ine.es/daco/daco42/nombyapel/nombres_por_edad_media.xlsx>
- **License:** **CC BY 4.0 / CC BY-SA 4.0** (per INE *Aviso Legal — Reutilización de la información*, permitting commercial and non-commercial redistribution and adaptation with source citation).
- **Attribution:** *Fuente: Instituto Nacional de Estadística (INE, España).*

### 4. Italy (`IT`) — Municipal Civil Registry (*Anagrafe*) Open Data via `dati.gov.it`
- **Publisher:** Comune di Reggio Emilia (*Ufficio Statistica / Anagrafe*), *Serie storica dei nomi dei residenti per classi di età e sesso* (indexed on the Italian national open-data portal `dati.gov.it`).
- **Origin page:** <https://opendata.comune.re.it/dataset/serie-storica-dei-nomi-dei-residenti-per-classi-di-eta-e-sesso>
- **License:** **Creative Commons Attribution 4.0 International (CC BY 4.0)**.
- **Attribution:** *Fonte: Comune di Reggio Emilia — Ufficio Statistica (CC BY 4.0).*

### 5. France (`FR`) — INSEE *Fichier des prénoms*
- **Publisher:** Institut national de la statistique et des études économiques (INSEE), *Fichier des prénoms* (civil-registry births in France since 1900 by sex).
- **Origin page:** <https://www.insee.fr/fr/statistiques/7633685> and <https://www.data.gouv.fr/datasets/fichier-des-prenoms-depuis-1900/>
- **Download URL:** <https://www.insee.fr/fr/statistiques/fichier/7633685/nat2022_csv.zip>
- **License:** **Licence Ouverte / Open Licence v2.0 (Etalab)**.
- **Attribution:** *Source : Insee, Fichier des prénoms.*

### 6. Germany (`DE`) — Municipal Civil Registries (*Standesämter*) Open Data
- **Publishers:**
  1. BerlinOnline GmbH / Berliner Landesamt für Bürger- und Ordnungsangelegenheiten (LABO), *Liste der häufigen Vornamen* (2012–2023 across Berlin boroughs; positioned first names `position = 1` prioritized so traditional second names such as *Maria* on boys do not skew first-name ratios): <https://github.com/berlin/haeufige-vornamen-berlin> (<https://daten.berlin.de>).
  2. Stadt Köln (*Standesamt*), *Vornamenstatistik* (Offene Daten Köln): <https://www.offenedaten-koeln.de/dataset/vornamen>.
- **Licenses:**
  1. Berlin: **Creative Commons Namensnennung 3.0 Deutschland (CC BY 3.0 DE)** — *Urheber: BerlinOnline GmbH, auf Basis von Daten des Berliner Landesamtes für Bürger- und Ordnungsangelegenheiten (LABO), <https://github.com/berlin/haeufige-vornamen-berlin>*.
  2. Köln: **Datenlizenz Deutschland – Zero – Version 2.0 (DL-DE Zero 2.0)**.

### 7. United Kingdom (`GB`) — Office for National Statistics (ONS)
- **Publisher:** Office for National Statistics (ONS), *Baby names in England and Wales: from 1996* (1996–2024 civil birth registrations for girls and boys).
- **Origin page:** <https://www.ons.gov.uk/peoplepopulationandcommunity/birthsdeathsandmarriages/livebirths/datasets/babynamesinenglandandwalesfrom1996>
- **License:** **Open Government Licence v3.0 (OGL)**.
- **Attribution:** *Contains public sector information licensed under the Open Government Licence v3.0 (Office for National Statistics).*

---

## Sources Evaluated and Left Out

- **Portugal (`PT`) — IRN (*Instituto dos Registos e do Notariado*):**
  The datasets *Registo de Nomes (Feminino)* and *Registo de Nomes (Masculino)* cataloged on
  `dados.gov.pt` (under CC BY-SA) point to `dados.justica.gov.pt`, which is offline / times out,
  while older PDF lists of admitted given names on `irn.justica.gov.pt` carry neither frequency
  counts nor an explicit open-data redistribution license. Portuguese-language given names are
  covered by the 100,000-name Brazilian IBGE Census table (`BR`) via language fallback (`pt`).
- **Italy — ISTAT *Contanomi*:**
  ISTAT offers *Contanomi* only as an interactive web calculator for top baby names since 1999
  without an official bulk CSV/XLSX open-data download; Italian civil-registry coverage instead
  uses the CC BY 4.0 municipal *Anagrafe* resident distribution above (which covers all living
  age cohorts and captures Italian gender-switching names such as *Andrea*, *Simone*, *Michele*,
  *Nicola*, *Daniele*, and *Gabriele*).
- **Germany — GfdS (*Gesellschaft für deutsche Sprache*) & Destatis:**
  Destatis does not publish a federal first-name frequency table (civil registration in Germany
  is municipal), and GfdS name rankings are commercial/proprietary and cannot be redistributed;
  German coverage instead uses official municipal *Standesamt* open data (Berlin LABO and Stadt
  Köln).

---

## Data License Note for `src/contacts/namedata/`

While Saudade's source code is licensed under `AGPL-3.0-or-later` (`LICENSE`), the compiled
statistical name table in `src/contacts/namedata/names.tsv.gz` incorporates CC BY-SA 4.0 census
data (Brasil.IO / IBGE and INE España) alongside CC0, CC BY, Etalab 2.0, DL-DE Zero 2.0, and
OGL v3.0 public-sector datasets, and is distributed under **CC BY-SA 4.0** with the attributions
above.
