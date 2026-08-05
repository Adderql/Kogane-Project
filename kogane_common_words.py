"""kogane_common_words.py — bundled vocabulary for the G1 hard-grounding
entity detector (kogane.py). This is data, not logic: a broad, lowercase
frozenset of ordinary English words (COMMON_WORDS) used to spot the
"unusual" token in a lowercase message (e.g. "whos asake" -> "asake" is
the only token NOT in this set, so it's the candidate entity — this is
what lets detection work with zero capital letters, unlike a proper-noun
regex). SELF_TERMS is a small separate set of words that refer to Kogane
itself / the machine, so a real entity name that happens to collide with
an ordinary word never gets swallowed by the self/machine exclusion path
in kogane.py.

Never modify kogane.py's detection LOGIC here — this file is pure data.
"""

_FUNCTION_WORDS = """
a an the this that these those some any no every each either neither
all both half many much more most less least few fewer several other
another such same own
i me my mine myself you your yours yourself yourselves he him his
himself she her hers herself it its itself we us our ours ourselves
they them their theirs themselves who whom whose which what whoever
whatever whichever
and or but nor so yet because although though while whereas if unless
until since as than that whether either neither once when whenever
where wherever after before
in on at by for with about against between into through during without
before after above below to from up down over under again further then
once here there why how not only own same too very can will just should
now also
is am are was were be been being do does did doing have has had having
shall should will would may might must could can ought need dare used
of off out
yes no not nothing something anything everything nobody somebody
anybody everybody none nowhere somewhere anywhere everywhere
""".split()

_COMMON_VERBS = """
be am is are was were been being have has had do does did doing say
says said saying go goes went gone going get gets got gotten getting
make makes made making know knows knew known knowing think thinks
thought thinking take takes took taken taking see sees saw seen seeing
come comes came coming want wants wanted wanting look looks looked
looking use uses used using find finds found finding give gives gave
given giving tell tells told telling work works worked working call
calls called calling try tries tried trying ask asks asked asking need
needs needed needing feel feels felt feeling become becomes became
becoming leave leaves left leaving put puts putting mean means meant
meaning keep keeps kept keeping let lets letting begin begins began
begun beginning seem seems seemed seeming help helps helped helping
talk talks talked talking turn turns turned turning start starts
started starting show shows showed shown showing hear hears heard
hearing play plays played playing run runs ran running move moves moved
moving like likes liked liking live lives lived living believe believes
believed believing bring brings brought bringing happen happens
happened happening write writes wrote written writing provide provides
provided providing sit sits sat sitting stand stands stood standing
lose loses lost losing pay pays paid paying meet meets met meeting
include includes included including continue continues continued
continuing set sets setting learn learns learned learning change
changes changed changing lead leads led leading understand understands
understood understanding watch watches watched watching follow follows
followed following stop stops stopped stopping create creates created
creating speak speaks spoke spoken speaking read reads reading allow
allows allowed allowing add adds added adding spend spends spent
spending grow grows grew grown growing open opens opened opening walk
walks walked walking win wins won winning offer offers offered offering
remember remembers remembered remembering love loves loved loving
consider considers considered considering appear appears appeared
appearing buy buys bought buying wait waits waited waiting serve serves
served serving die dies died dying send sends sent sending expect
expects expected expecting build builds built building stay stays
stayed staying fall falls fell fallen falling cut cuts cutting reach
reaches reached reaching kill kills killed killing remain remains
remained remaining suggest suggests suggested suggesting raise raises
raised raising pass passes passed passing sell sells sold selling
require requires required requiring report reports reported reporting
decide decides decided deciding pull pulls pulled pulling break breaks
broke broken breaking explain explains explained explaining hope hopes
hoped hoping develop develops developed developing carry carries
carried carrying draw draws drew drawn drawing choose chooses chose
chosen choosing check checks checked checking wish wishes wished
wishing describe describes described describing agree agrees agreed
agreeing recognize recognizes recognized recognizing avoid avoids
avoided avoiding remove removes removed removing push pushes pushed
pushing reduce reduces reduced reducing reach cover covers covered
covering close closes closed closing pick picks picked picking wear
wears wore worn wearing apply applies applied applying identify
identifies identified identifying join joins joined joining teach
teaches taught teaching act acts acted acting share shares shared
sharing arrive arrives arrived arriving die improve improves improved
improving cost costs finish finishes finished finishing settle settles
settled settling save saves saved saving fill fills filled filling own
owns owned owning notice notices noticed noticing prepare prepares
prepared preparing report catch catches caught catching increase
increases increased increasing enjoy enjoys enjoyed enjoying deal deals
dealt dealing plan plans planned planning drop drops dropped dropping
form forms formed forming visit visits visited visiting collect
collects collected collecting hit hits hitting connect connects
connected connecting communicate communicates communicated
communicating claim claims claimed claiming reveal reveals revealed
revealing prove proves proved proving base bases based basing address
addresses addressed addressing express expresses expressed expressing
manage manages managed managing operate operates operated operating
achieve achieves achieved achieving involve involves involved involving
support supports supported supporting focus focuses focused focusing
handle handles handled handling refer refers referred referring hold
holds held holding treat treats treated treating replace replaces
replaced replacing produce produces produced producing complete
completes completed completing eat eats ate eaten eating drink drinks
drank drunk drinking sleep sleeps slept sleeping wake wakes woke waking
sing sings sang sung singing dance dances danced dancing laugh laughs
laughed laughing cry cries cried crying smile smiles smiled smiling
travel travels travelled travelling ride rides rode ridden riding drive
drives drove driven driving fly flies flew flown flying swim swims
swam swum swimming climb climbs climbed climbing jump jumps jumped
jumping throw throws threw thrown throwing catch shoot shoots shot
shooting kick kicks kicked kicking touch touches touched touching taste
tastes tasted tasting smell smells smelled smelling listen listens
listened listening speak count counts counted counting measure
measures measured measuring weigh weighs weighed weighing fix fixes
fixed fixing repair repairs repaired repairing break clean cleans
cleaned cleaning wash washes washed washing cook cooks cooked cooking
bake bakes baked baking mix mixes mixed mixing pour pours poured
pouring boil boils boiled boiling burn burns burned burning freeze
freezes froze frozen freezing melt melts melted melting shake shakes
shook shaken shaking hang hangs hung hanging lift lifts lifted lifting
lower lowers lowered lowering rise rises rose risen rising sink sinks
sank sunk sinking float floats floated floating slide slides slid
sliding roll rolls rolled rolling spin spins spun spinning twist twists
twisted twisting bend bends bent bending fold folds folded folding
wrap wraps wrapped wrapping tie ties tied tying untie cut copy copies
copied copying paste pastes pasted pasting delete deletes deleted
deleting cancel cancels cancelled cancelling confirm confirms confirmed
confirming approve approves approved approving reject rejects rejected
rejecting accept accepts accepted accepting refuse refuses refused
refusing deny denies denied denying permit permits permitted permitting
forbid forbids forbade forbidden forbidding warn warns warned warning
guess guesses guessed guessing assume assumes assumed assuming imagine
imagines imagined imagining dream dreams dreamed dreaming wonder
wonders wondered wondering doubt doubts doubted doubting trust trusts
trusted trusting fear fears feared fearing worry worries worried
worrying relax relaxes relaxed relaxing rest rests rested resting
""".split()

_COMMON_NOUNS = """
time year people way day man thing woman life child world school state
family student group country problem hand part place case week company
system program question work government number night point home water
room mother area money story fact month lot right study book eye job
word business issue side kind head house service friend father power
hour game line end member law car city community name president team
minute idea body information back parent face others level office door
health person art war history party result change morning reason
research girl guy moment air teacher force education foot boy age
policy everything process music market sense nation plan college
interest death experience effect use class control care field
development role effort rate heart drug show leader light voice wife
whole police mind price report decision son view relationship town road
arm form food value few 2020 development across during including until
against without within along following across behind plus except
around toward upon
computer phone laptop desktop internet email website browser software
app application program file folder document photo picture video music
song album artist band singer musician actor actress director movie
film show series episode season game player team match sport league
club stadium city country capital continent ocean river mountain lake
forest desert island planet star sun moon sky cloud rain snow wind
storm season spring summer autumn winter holiday birthday wedding
funeral party festival celebration ceremony award prize trophy medal
company business corporation brand product service industry market
economy government president minister senator congress parliament
election vote law rule policy court judge lawyer doctor nurse hospital
patient medicine disease illness treatment surgery vaccine virus
bacteria cell gene dna body brain heart lung liver kidney bone muscle
skin hair blood breath sound light color shape size weight height
length width depth distance speed temperature pressure energy power
force gravity light heat cold water fire earth air metal wood plastic
glass paper cloth cotton silk wool leather rubber stone rock sand soil
mineral gold silver copper iron steel oil gas coal electricity battery
engine machine tool wheel gear button screen keyboard mouse camera
microphone speaker headphone charger cable wire network signal
connection password account profile message text call chat notification
reminder alarm calendar schedule appointment meeting deadline task
project report presentation lecture class course lesson exam test quiz
grade degree diploma certificate university college campus classroom
library laboratory workshop factory office building apartment house
home kitchen bathroom bedroom living dining garden yard garage roof
wall floor ceiling window door key lock chair table desk bed sofa couch
shelf cabinet drawer mirror lamp candle clock watch calendar map chart
graph diagram picture painting drawing sculpture photograph poster
sign symbol logo flag uniform costume dress shirt pants jeans jacket
coat sweater skirt suit tie shoe boot sock hat cap glove scarf belt bag
purse wallet suitcase backpack umbrella glasses sunglasses ring necklace
bracelet earring watch perfume makeup soap shampoo towel blanket pillow
sheet curtain carpet rug mat broom vacuum bucket mop sponge detergent
bottle jar can box bag basket container package parcel letter envelope
stamp postcard newspaper magazine article column headline advertisement
commercial billboard banner slogan brand trademark patent license
contract agreement deal negotiation deal transaction payment invoice
receipt refund discount coupon voucher budget expense income salary
wage tax fee fine debt loan credit interest investment profit loss
saving account bank branch teller cashier customer client vendor
supplier retailer wholesaler manufacturer factory warehouse shipment
delivery package logistics transport truck train ship plane airport
station terminal platform ticket passenger driver pilot captain crew
luggage baggage cargo route destination journey trip vacation tour
guide tourist visitor traveler passport visa border customs immigration
citizen resident neighbor stranger crowd audience spectator fan
supporter opponent rival enemy ally partner colleague coworker boss
manager employee employer staff worker labor union strike protest
demonstration rally march speech debate discussion argument conflict
war peace treaty alliance army soldier officer general weapon gun
bullet bomb missile tank aircraft carrier fleet navy troop battle
victory defeat surrender rebellion revolution independence freedom
democracy dictatorship monarchy republic empire kingdom colony
territory region province district county village town city capital
metropolis suburb neighborhood community society culture tradition
custom ritual religion faith belief god goddess prayer temple church
mosque synagogue priest monk nun pilgrim saint sin virtue sermon
scripture bible quran torah heaven hell soul spirit ghost angel demon
myth legend folklore fairy tale fable proverb riddle joke rumor gossip
secret mystery clue evidence proof witness suspect victim criminal
crime theft robbery murder assault fraud corruption bribery scandal
investigation trial verdict sentence prison jail guard warden parole
probation
number amount total sum average percent percentage fraction ratio
decimal equation formula function variable constant graph statistic
data database record file spreadsheet table chart diagram model
simulation experiment hypothesis theory principle law rule pattern
trend sample population survey questionnaire interview response
feedback opinion attitude belief value ethic moral principle standard
criterion benchmark goal objective target mission vision strategy
tactic plan scheme approach method technique procedure process step
stage phase cycle sequence order priority category type kind sort
class group set collection series batch bundle pile stack heap layer
level tier rank grade status position role duty responsibility
obligation right privilege benefit advantage disadvantage drawback
limitation restriction requirement condition term clause provision
exception loophole flaw defect error mistake bug glitch crash failure
success achievement accomplishment milestone breakthrough discovery
invention innovation improvement upgrade update version release edition
model brand style design pattern texture material fabric ingredient
recipe dish meal breakfast lunch dinner snack dessert appetizer course
menu restaurant cafe diner bar pub kitchen chef cook waiter waitress
bill tip reservation table seat kid baby toddler teenager adult senior
elder generation ancestor descendant relative cousin uncle aunt nephew
niece grandparent grandchild sibling brother sister spouse husband
partner fiance boyfriend girlfriend crush date romance love marriage
divorce breakup engagement anniversary
weekend today tomorrow yesterday tonight morning afternoon evening
noon midnight second minute hour week month year decade century era
period duration deadline schedule timetable timeline calendar clock
watch alarm timer stopwatch season holiday festival birthday anniversary
""".split()

_COMMON_ADJECTIVES = """
good new first last long great little own other old right big high
different small large next early young important few public bad same
able better best worse worst worth free full easy hard fast slow high
low near far real true false sure certain clear simple complex complete
plain fine nice happy sad angry afraid glad proud calm quiet loud bright
dark light heavy strong weak rich poor cheap expensive fresh rotten
clean dirty warm hot cold cool wet dry hard soft smooth rough sharp
dull straight curved round square flat deep shallow wide narrow thick
thin tall short fat skinny beautiful ugly pretty handsome cute lovely
gorgeous plain attractive strange odd weird normal usual unusual common
rare special ordinary typical particular specific general vague obvious
clear confusing simple complicated difficult easy possible impossible
likely unlikely probable certain uncertain sure unsure confident
nervous excited bored interested curious surprised shocked amazed
confused frustrated annoyed upset worried anxious relaxed comfortable
uncomfortable safe dangerous risky secure stable unstable strong weak
powerful weak capable incapable able unable willing unwilling ready
unready prepared unprepared available unavailable busy free open closed
public private local national international global regional urban rural
modern ancient traditional contemporary classic vintage recent old
fashioned trendy popular famous unknown known familiar unfamiliar
foreign domestic native original fake genuine authentic legitimate
illegal legal official unofficial formal informal casual serious funny
silly ridiculous absurd sensible reasonable logical illogical rational
irrational smart clever intelligent stupid foolish wise dumb bright
dim naive experienced skilled unskilled talented gifted average
mediocre excellent outstanding remarkable impressive disappointing
terrible awful horrible wonderful amazing fantastic incredible unbelievable
believable convincing persuasive effective ineffective efficient
inefficient productive unproductive useful useless helpful unhelpful
important unimportant significant insignificant essential necessary
unnecessary optional mandatory required voluntary automatic manual
digital analog electric mechanical physical mental emotional spiritual
social political economic financial commercial industrial technical
scientific medical legal educational cultural historical geographical
environmental biological chemical physical natural artificial synthetic
organic inorganic renewable nonrenewable sustainable unsustainable
healthy unhealthy nutritious harmful safe hazardous toxic poisonous
edible inedible fresh stale ripe unripe raw cooked baked fried grilled
roasted boiled steamed frozen canned packaged homemade store bought
handmade custom personalized generic branded unbranded expensive cheap
affordable overpriced worthless valuable priceless precious rare common
scarce abundant plentiful limited unlimited endless finite infinite
temporary permanent brief lengthy short long quick slow fast rapid
gradual sudden immediate delayed early late punctual overdue current
outdated obsolete cutting edge advanced basic elementary intermediate
beginner expert professional amateur skilled unskilled trained
untrained qualified unqualified certified licensed authorized
unauthorized approved disapproved accepted rejected included excluded
present absent visible invisible audible inaudible loud quiet noisy
silent bright dim colorful colorless plain fancy elegant simple
sophisticated crude refined polite rude kind cruel gentle harsh
friendly hostile welcoming unwelcoming generous stingy selfish
selfless honest dishonest loyal disloyal faithful unfaithful trustworthy
untrustworthy reliable unreliable dependable undependable responsible
irresponsible mature immature adult childish grown young old elderly
middle aged senior junior senior first second third fourth fifth final
initial ultimate primary secondary main minor major central peripheral
core surface deep shallow inner outer internal external upper lower
top bottom front back left right north south east west central
northern southern eastern western
""".split()

_COMMON_ADVERBS = """
also not just now then more so very too only well even back there
here still well again ever never always often sometimes usually rarely
seldom occasionally frequently constantly continuously immediately
instantly quickly slowly gradually suddenly eventually finally
recently lately currently previously formerly originally initially
ultimately essentially basically generally specifically particularly
especially mainly mostly partly entirely completely totally absolutely
definitely certainly probably possibly perhaps maybe actually really
truly honestly clearly obviously apparently seemingly surprisingly
unfortunately fortunately hopefully luckily sadly happily quietly
loudly softly gently roughly carefully carelessly easily hardly barely
almost nearly approximately exactly precisely directly indirectly
straight ahead forward backward sideways upward downward inward outward
together apart alone accordingly consequently therefore thus hence
moreover furthermore however nevertheless nonetheless meanwhile
otherwise instead besides anyway anyhow somehow somewhat rather quite
pretty fairly extremely incredibly remarkably exceptionally
significantly substantially considerably slightly barely hardly scarcely
""".split()

_NUMBERS_DATES = """
zero one two three four five six seven eight nine ten eleven twelve
thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty
thirty forty fifty sixty seventy eighty ninety hundred thousand million
billion trillion first second third fourth fifth sixth seventh eighth
ninth tenth monday tuesday wednesday thursday friday saturday sunday
january february march april may june july august september october
november december spring summer autumn fall winter today tomorrow
yesterday morning afternoon evening night noon midnight week month year
decade century
""".split()

_MISC_TECH_GAMING_ASSISTANT = """
open close start stop pause resume play skip next previous shuffle
repeat mute unmute volume louder quieter increase decrease
brightness contrast setting settings preference option options
profile account login logout signin signout signup register password
username email address phone number contact contacts message messages
chat call video audio mic camera screen display monitor window tab
browser tab search query result results link url website page site
download upload install uninstall update upgrade version patch bug
error crash freeze lag latency ping server client host connection
wifi bluetooth network offline online status update notification alert
reminder timer alarm clock stopwatch battery charge charger plug cable
port usb hdmi keyboard mouse controller joystick gamepad headset
speaker microphone webcam printer scanner router modem laptop desktop
tablet smartphone device gadget hardware software firmware driver
system application program app extension plugin widget icon menu
toolbar sidebar taskbar desktop wallpaper theme font size color
brightness resolution screenshot recording stream streaming livestream
video call voice chat text message reply forward attachment file folder
document spreadsheet presentation slide template draft copy paste cut
undo redo save autosave backup restore sync cloud storage drive disk
memory ram processor cpu gpu graphics card motherboard chip circuit
board sensor chip battery power supply case cooling fan heatsink
game gaming gamer player match round level stage boss enemy npc quest
mission task objective achievement trophy badge rank tier league
leaderboard score points health mana stamina inventory item weapon
armor shield spell skill ability character avatar hero villain team
squad guild clan server lobby matchmaking queue lag ping frame rate fps
console pc mobile controller keyboard mouse headset stream
server channel voice text chat emote sticker gif meme
reaction react like comment share subscribe follow unfollow block report
playlist queue shuffle repeat like unlike favorite favorites
recommendation recommended trending popular chart top hits new release
single ep album mixtape soundtrack genre pop rock rap hiphop jazz blues
country reggae afrobeats amapiano gospel classical electronic dance
folk metal punk indie soul rnb
kogane assistant reminder note task list schedule appointment
""".split()

_GREETINGS_FILLERS = """
hi hey hello yo sup howdy greetings morning evening afternoon
thanks thank please sorry excuse pardon welcome cheers
yes no yeah yep yup nah nope sure okay ok alright fine cool nice great
awesome cool bye goodbye later farewell see
weather forecast temperature humidity rain sunshine sunny cloudy windy
detail details maintenance upgrade update outage downtime uptime backup
restore repair fix issue ticket ticketing ping pong test testing
refresh reload
""".split()

# Words the entity-detection classifier treats as "about Kogane itself /
# the machine", never as a candidate real-world entity name.
SELF_TERMS = frozenset({
    "kogane", "you", "yourself", "your", "yours", "assistant", "system",
    "app", "application", "program", "computer", "pc", "machine",
    "device", "shikigami",
})

COMMON_WORDS = frozenset(
    w.lower() for w in (
        _FUNCTION_WORDS + _COMMON_VERBS + _COMMON_NOUNS + _COMMON_ADJECTIVES
        + _COMMON_ADVERBS + _NUMBERS_DATES + _MISC_TECH_GAMING_ASSISTANT
        + _GREETINGS_FILLERS
    )
)
