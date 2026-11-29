# Pilot report 20261129T095212Z

Started 20261129T095212Z, finished unknown. Cost this run: $0.2391; cumulative: $2.7112.

## Funnel

| stage | count |
|---|---|
| documents collected | 200 |
| documents read | 200 |
| chunks | 658 |
| filtered out (rule) | 0 |
| filtered out (keyword) | 5 |
| filtered out (llm) | 257 |
| signals | 383 |
| projects | 107 |
| shown (act_now/monitor) | 95 |
| hidden: expired | 6 |
| hidden: not_a_project:curriculum | 1 |
| hidden: not_a_project:initiative_only | 1 |
| hidden: not_a_project:policy | 3 |
| hidden: tendered | 1 |

## Errors

| kind | count |
|---|---|
| fetch | 0 |
| parse | 4 |
| llm | 11 |
| extract | 11 |
- parse: https://ahjojulkaisu.hel.fi/83602AAD-FE36-CCD8-A40C-A1C02D500000.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/54/5439c9dbc7d08f15366735a19a306f5f83b69db8fe8ab9d228db1be4a94f8dfb.pdf'
- parse: https://ahjojulkaisu.hel.fi/59298602-5133-C240-81DC-A1CE2F800005.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/da/da73735e847ebf8225611e39838354f997ad1262d8a779953769db12a23f5cd0.pdf'
- parse: https://ahjojulkaisu.hel.fi/6BF3C4A4-49E4-C6D0-9535-A1CE2F100000.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/01/01ed13207dc2a538e1a899e845106535ed0615db2af32e26727ca31049734109.pdf'
- parse: https://ahjojulkaisu.hel.fi/6625740F-5556-CCB5-9726-A1BEB0200000.pdf - missing file: [Errno 2] No such file or directory: 'data/raw/da/dab8d22b1d3f0b07e5d9271c0e4ac90ee51afa34bb3877a49f834cd873f09b88.pdf'
- llm: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- llm: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/7CC7D6D1-CE9E-CD17-B526-A1E853100001.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/0729C06E-1113-C31E-978C-A1E857100000.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - attempt 1: model returned invalid JSON twice
- extract: https://ahjojulkaisu.hel.fi/5D1B390B-AC61-C8CB-BCF6-A1E858000003.pdf - attempt 1: model returned invalid JSON twice

## Checks

| check | result | detail |
|---|---|---|
| no window starts before first evidence | PASS | 0 of 424 windows start before first evidence |
| no hidden class is shown | PASS | 0 hidden items shown |
| dates agree across table, next step and sales note | PASS | 0 disagreements in 95 projects |
| every shown service has a supplier profile and a source link | PASS | 0 shown items without a supplier profile or source link |
| all regression tests pass | PASS | 13 tests, 0 failures, 0 errors |
| dashboard generated from this pilot | PASS | output/dashboard.html |
| KPI: precision (shown projects' signals) >= 85% | FAIL | 80.0% (n=30) |
| KPI: timing supported by source >= 90% | FAIL | 83.3% (n=30) |

## KPIs

| kpi | value | target | n | result |
|---|---|---|---|---|
| precision (shown projects' signals) | 0.8 | >= 85% | 30 | FAIL |
| timing supported by source | 0.8333 | >= 90% | 30 | FAIL |

## Cost and time per step

| step | seconds | calls | cached | cost_usd | list_cost_usd |
|---|---|---|---|---|---|
| engage | 0.2 | 0 | 0 | 0.0000 | 0.0000 |
| evaluate |  | 30 | 0 | 0.1332 | 0.1332 |
| extract | 196.6 | 396 | 384 | 0.0828 | 1.1629 |
| filter | 1.0 | 653 | 653 | 0.0000 | 0.1344 |
| judge | 29.4 | 0 | 0 | 0.0000 | 0.0000 |
| merge | 155.6 | 483 | 339 | 0.0148 | 0.0553 |
| pipeline_total | 392.6 | 0 | 0 | 0.0000 | 0.0000 |
| read | 0.8 | 0 | 0 | 0.0000 | 0.0000 |
| relevance | 0.1 | 0 | 0 | 0.0000 | 0.0000 |
| sales_note | 38.2 | 95 | 67 | 0.0083 | 0.0288 |
| score | 0.1 | 0 | 0 | 0.0000 | 0.0000 |

## Diff vs previous pilot

Added 107, removed 0, reclassified 0.
- added: additional and temporary education facilities siilitie 16 länsi herttoniemi and orkotie 7 jakomäki
- added: apollonkatu tram stop safety and capacity improvement apollonkadun raitiovaunupysäkki
- added: bus driver rest and sanitary facilities network development helsinki joukkoliikenteen kuljettajien tauko ja saniteettitilojen turvaaminen helsingissä
- added: development of housing services for swedish speaking persons with intellectual disabilities
- added: empirenkuja renessanssinkuja and jugendinkuja pedestrian streets
- added: eteläinen makasiinikatu street renewal
- added: eteläranta street renewal
- added: eteläsataman saarten asemakaava zoning and development of eteläsatama islands
- added: eteläsatamanaukio new square
- added: extension of building ban in helsinki city centre rakennuskiellon pidentäminen kantakaupungin alueilla
- added: extension of restricted building prohibition in helsinki city center rajattu rakennuskielto nro 13048
- added: forest themed playground mustikkamaa metsäinen leikkipuisto mustikkamaa
- added: hakaniemenranta plot 11209 1 development
- added: harakan pier repair harakan laiturin korjaus
- added: heavy maintenance of m300 metro trains m300 metrojunien raskashuolto
- added: helsinki ice hall roof basic renovation helsingin jäähalli vesikaton perusparannus
- added: hietalahti market hall renovation hietalahden kauppahalli
- added: improvement of pedestrian lighting in north helsinki pohjois helsinki
- added: increase of litter bins and street lighting in northeast helsinki koillis helsinki
- added: infrastructure works streets traffic areas and utility relocations in kivitorpan area
- added: itäkeskus public transport terminal kaupunkiliikenne oy s share
- added: kaivokatu first construction phase kaivokadun ensimmäinen rakentamisvaihe
- added: katajanokka customs and warehouse building development katajanokan tulli ja pakkahuone
- added: kontula health station relocation and building future use
- added: kontula house library social and community services kontulatalo
- added: kontulankuja infill residential construction and parking facility mellunkylän kontulankujan asemakaavan muutos nro 12981
- added: kontulatalo new multi service city building in kontula
- added: kruunusillat infrastructure project
- added: kruunuvuorenranta streets project
- added: laajasalo kruunuvuorenranta residential block laajasalon kruunuvuorenranta tontti 49333 1
- added: laakavuori block house with expanded school and daycare facilities laakavuoren korttelitalo
- added: lahdenväylä and ilmasillantie interchange implementation lahdenväylän ja ilmasillantien eritasoliittymän toteuttaminen
- added: lauttasaari northeast area zoning plan amendment and building ban extension lauttasaaren koillisosan rakennuskiellon pidentäminen
- added: lease renewal of school plot for hoitopedagoginen rudolf steiner school koulutontin uudelleen vuokraaminen hoitopedagogisen rudolf steiner koulun kannatusyhdistykselle
- added: led street lighting upgrade and lighting improvement in maunula maunulan ulkovalaistusmuutos
- added: lighting improvement near tempo arena tapulikaupunki sports center
- added: maintenance responsibility transfer and expansion for mäkelänkatu extension and itäväylä
- added: makasiinilaituri new quay area
- added: makasiininpuisto park plan makasiininpuisto puistosuunnitelma
- added: makasiininranta preliminary construction phase 1
- added: malmi airport hangar conversion malmin lentoaseman hangaari
- added: malmi district infrastructure works
- added: malminkartano heart apollon school primary and pre primary education malminkartanon sydän apollon koulu ala aste es
- added: mannerheimintie overhead wire and track power system upgrade
- added: maunula primary school renovation and extension maunulan ala asteen koulu månsas lågstadieskola
- added: maunula talo square safety and outdoor fitness equipment development maunula talon aukion turvallisuuden parantaminen
- added: medialukio extension and pikku finlandia conversion to high school use helsingin medialukio medialukion lisätila ja pikku finlandian muutos lukiokäyttöön
- added: mellunkylä district infrastructure works
- added: mellunmäki centre zoning amendment mellunmäen keskuksen asemakaavan muutos
- added: meri rastila district infrastructure works
- added: mäkelänkatu extension boulevardisation and related structural asset management
- added: new and extension building projects for culture and leisure sector kulttuuri ja vapaa aikatoimialan uudis ja lisärakennushankkeet
- added: new and extension building projects for education and training sector kasvatus ja koulutustoimialan uudis ja lisärakennushankkeet
- added: new daycare center harbonkatu 8 meri rastila päiväkoti harbonkatu 8
- added: new library kruunuvuorenranta kruunuvuorenrannan kirjasto
- added: new school and daycare buildings hermanni tontti 21689 1
- added: new school building and outdoor sports area vattuniemi vattuniemen ala aste
- added: new utility networks construction water supply district heating electricity and telecommunications
- added: office building itämerenkatu 5 länsisatama toimitilarakennus itämerenkatu 5
- added: olympiastadion square renovation olympiastadioninaukion perusparannus
- added: outdoor lighting improvement in northern helsinki pohjois helsinki
- added: pakkahuoneenlaituri new quay area
- added: paloheinä outdoor lodge renovation paloheinän ulkoilumaja po perusparannus
- added: pasila infrastructure pre construction
- added: pasila library renovation pasilan kirjasto pasilan kirjaston perusparannus
- added: port operations relocation from olympiaterminaali and eteläranta
- added: port tunnel project satamatunnelihanke
- added: re leasing of school plot to suomalaisen yhteiskoulun osakeyhtiö haaga plot 29076 13
- added: relocation of port operations from olympiaterminaali and eteläranta
- added: renovation of aurinkolahti primary school aurinkolahden peruskoulu aurinkokoulu pääkoulu
- added: renovation of aurinkolahti primary school päiväkoti auringonpilk daycare
- added: renovation of brändö primary and secondary school brändö lågstadieskola gymnasium
- added: renovation of crusellin primary school ruoholahti crusellin peruskoulu ruoholahden a a lpk ja tvo
- added: renovation of daghemmet lasse maja daycare
- added: renovation of haaga primary school päiväkoti haagan eskarit
- added: renovation of helsingin työväenopiston opistotalo facade and roof
- added: renovation of käpylinna building käpylinnan kunnostaminen
- added: renovation projects for culture and leisure sector kulttuuri ja vapaa aikatoimialan korjausrakennushankkeet
- added: renovation projects for education and training sector kasvatus ja koulutustoimialan korjausrakennushankkeet
- added: renovation projects for social and health care and rescue services sosiaali ja terveyshuollon sekä pelastustoimen korjausrakennushankkeet
- added: replacement new building tuomarinkylän kartano tuomarinkylän kartano stara po korvaava uudisrakennus
- added: residential and commercial building malmi kirkonkyläntie 10 and 12 malmin kirkonkyläntie 10 n ja 12 n asemakaavan muutos
- added: residential development at siltakyläntie 11 ak block
- added: residential infill construction at rakuunantie 17 munkkiniemi
- added: ressun upper secondary school ib replacement spaces renovation and functional change ressun lukion ib korvaavat tilat
- added: rikhardinkatu library renovation rikhardinkadun kirjasto rikhardinkadun kirjaston perusparannus
- added: roihuvuori primary school extension roihuvuoren ala aste laajennus
- added: sale of building at armas lindgrenin tie 2 helsinki
- added: sale of residential apartment block plots nihti sörnäinen tontit 10672 3 and 10672 4
- added: satamatunneli harbor tunnel
- added: sophie mannerheim main school renovation and extension sophie mannerheimin pääkoulun perusparannus ja laajennus
- added: street planning laivasillankatu and related streets kaartinkaupunki ullanlinna katusuunnitelmat laivasillankatu eteläranta eteläinen makasiinikatu eteläsatamanaukio pakkahuoneenlaituri makasiinilaituri empirenkuja renessanssinkuja jugendinkuja
- added: suursuon virastotalo renovation suursuonlaita 1
- added: suutarila siltamäki centre zoning amendment nro 13019
- added: technical museum renovation tekniikan museo kuninkaankartanon perusparannus
- added: tivolitie multipurpose building new build tivolitien monitoimitalo uudisrakennus
- added: transfer of helsinki internal medicine outpatient clinic s general internal medicine and gastroenterological specialized care to hus group helsingin kaupungin sisätautien poliklinikan yleissisätautien ja gastroenterologisen erikoissairaanhoidon siirtäminen
- added: trumpetin skatepark and sports fields renovation trumpetin skeittipaikka ja kentät
- added: töölö sports hall renovation töölön kisahalli töölön kisahallin perusparannus
- added: töölönlahdenpuisto park plan töölönlahdenpuisto puistosuunnitelma
- added: urban construction and renovation guidelines update rakennusjärjestyksen uusiminen
- added: utility network relocation in siltamäki center
- added: water supply network construction in siltamäki center
- added: western trams länsiratikat
- added: zoning amendment and development munkkiniemi kivitorpan area and turunväylä office block asemakaavan muutos nro 12903
- added: zoning amendment at kaupintie and kantelettarentie intersection pohjois haaga and kannelmäki asemakaavan muutos nro 13024
- added: zoning amendment for siltakyläntie 9 and 11 suutarila asemakaavan muutos nro 13002

## Example projects

| name | class | score | best window | next step | budget EUR | source |
|---|---|---|---|---|---|---|
| Kontulankuja infill residential construction and parking facility (Mellunkylän Kontulankujan asemakaavan muutos nro 12981) | monitor | 70 | main_contract 2027-08-19..2028-03-19 | Contact Anna Villeneuve, kaupunginsihteeri from 2027-08 about Main contract (estimated tender 2028-05). | 300000.0 | https://paatokset.hel.fi/fi/asia/hel-2024-009445/e820c56b-6bcd-c602-9ddd-a1e476d00004 |
| Heavy maintenance of M300 metro trains (M300-metrojunien raskashuolto) | act_now | 68 | main_contract 2026-05-12..2027-08-05 | Contact Timo Lindén now about Building services (HVAC, electrical, plumbing): the contact window closes 2027-08, before the estimated tender 2027-10. | 11533000.0 | https://paatokset.hel.fi/fi/asia/hel-2024-003560/249c9c97-1c77-40b0-a1c6-dc0c0103e385 |
| Mellunmäki Centre zoning amendment (Mellunmäen keskuksen asemakaavan muutos) | act_now | 68 | project_management 2026-01-18..2027-05-20 | Contact kaupunginsihteeri Anna Villeneuve now about Project and construction management: the contact window closes 2027-05, before the estimated tender 2027-07. | 25600000.0 | https://paatokset.hel.fi/fi/asia/hel-2019-001658/17bae8a5-33e1-c224-b82f-a1e476c00003 |
| Suutarila, Siltamäki Centre zoning amendment (nro 13019) | monitor | 68 | main_contract 2027-12-01..2028-09-30 | Contact Lassi Mustonen, Arkkitehti, asemakaavoitus from 2027-12 about Main contract (estimated tender 2028-11). | 1180000.0 | https://paatokset.hel.fi/fi/asia/hel-2023-000412/098b7d9e-9fee-45bd-bf65-246bd2e2cae0 |
| Sale of residential apartment block plots, Nihti, Sörnäinen (tontit 10672/3 and 10672/4) | monitor | 68 | furniture_fixtures 2027-11-19..2028-03-01 | Contact Kaupunkiympäristön toimiala, maaomaisuuden kehittäminen ja tontit -palvelu from 2027-11 about Furniture and fixtures (estimated tender 2028-05). | 10000000.0 | https://paatokset.hel.fi/fi/asia/hel-2026-018156/e48e481d-d6d0-4abc-9e97-9c7e434d0171 |
