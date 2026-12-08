"""All bot wording in one place: language style is open decision 6."""

PENDING_APPROVAL = "Aapka access abhi approve nahi hua hai. Admin ke approve karne ka intezaar karein."
WELCOME = "Namaste {name}! Aapka account approve ho gaya. Ab aapke kaam yahan milenge."
LINK_INVALID = "Yeh link kaam nahi kar raha. Admin se naya link maangein."
LINK_ACCEPTED = "Shukriya {name}. Admin ke approve karte hi aapko message milega."
ALREADY_ENROLLED = ("Yeh account abhi {name} ke naam se juda hai, isliye yeh link kaam nahi karega. "
                    "Ek account ek hi vyakti ho sakta hai. Naye naam se judna ho to admin pehle {name} "
                    "ko deactivate ya delete kare, phir yahi link dobara kholiye.")
NOT_ENROLLED = "Aap abhi registered nahi hain. Admin se start link maangein."
DEACTIVATED = "Aapka access band kar diya gaya hai. Zaroorat ho to admin se baat karein."

ASK_ASSIGNEE = "Yeh kaam kisko dena hai?"
ASK_DEADLINE = "Yeh kaam kab tak chahiye?"
ASK_ASSIGNEE_AND_DEADLINE = "Yeh kaam kisko dena hai, aur kab tak?"
ASK_UNKNOWN_PERSON = "'{name}' naam ka koi registered nahi mila. Kisko dena hai?"
ASK_WHICH_PERSON = "'{name}' naam ke {count} log hain: {options}. Kaunse wale ko dena hai?"
ASK_TITLE = "Kya kaam karna hai?"
GROUP_QUESTION = "{name}, {question}"
CLARIFICATION_EXPIRED = "Pichhle sawaal ka jawab nahi mila, isliye woh kaam nahi bana. Zaroorat ho to dobara bhejein."
ASK_WHICH_TASK = "Kaunsa kaam? {options}"
ASK_WHAT = "Kya kaam hai, kisko dena hai aur kab tak?"
ASK_PAST_DEADLINE = "{when} to nikal chuka hai. Sahi deadline batayein."
ASK_LIST_OWNER = "'{title}' kiske paas hai?"

# ---- task messages: a header, then the same card every time ----
# Code fills these in; the model never writes them, so they are instant and always
# laid out the same. Empty fields are left out of the card.
CARD_FIELDS = (("title", "Kaam"), ("assignee", "Kisko"), ("team", "Team"), ("deadline", "Kab tak"),
               ("status", "Status"), ("assigner", "Kisne diya"), ("given", "Kab diya"))


def card(header: str, fields: dict, after: str = "") -> str:
    body = "\n".join(f"{label}: {fields[key]}" for key, label in CARD_FIELDS if fields.get(key))
    return "\n\n".join(part for part in (header, body, after) if part)


CONFIRM_TASK = "Naya kaam confirm karein:"
CONFIRM_DUPLICATE_TASK = "{assignee} ke paas yeh kaam pehle se hai. Phir bhi naya kaam banaun?"
DUPLICATE_EXISTING = "Pehle wala kaam:\n{title} (kab tak: {deadline})"
CONFIRM_LIST = "Yeh list sahi hai?\n{lines}"
CONFIRM_TERM_CHANGE = "Yeh badlaav confirm karein:"
CONFIRM_CROSS_TEAM = "{text}\nKisko: {recipients}"
CONFIRM_INFO_CORRECTION = "Yeh sudhar in logon ko bhejein?\nPehle: {old}\nAb: {new}\nKisko: {recipients}"

CHANGED = "Kya badla:\n{change}"
TASK_NEW = "Naya kaam"
OWNER_ASSIGNED = "Owner ne aapki team ko naya kaam diya hai"
OWNER_ASSIGNED_AFTER = "Is kaam par nazar rakhiye. Koi update ya badlaav chahiye to mujhe yahan bata dijiye."
OWNER_ALERT = "Naya kaam diya gaya"
OWNER_STATUS_SET = "Theek hai, status badal diya."
TASK_HELP = "\n\nIs kaam mein koi update, badlaav ya aur kuch chahiye to bas mujhe yahan bata dijiye."
TASK_WITHDRAWN = "Yeh kaam ab aapke paas nahi hai. {new} ko de diya gaya hai."
TASK_UPDATED = "Aapka kaam badal gaya hai"
TASK_UPDATED_OWNER = "Kaam badla gaya"
TASK_CHANGE_DONE = "Theek hai, kaam update ho gaya."
TASK_CANCEL_DONE = "Theek hai, yeh kaam hata diya gaya hai."
TASK_CANCELLED = "Yeh kaam ab aapko nahi karna hai. Hata diya gaya hai."
TASK_CANCELLED_OWNER = "Kaam hata diya gaya"
CANCELLED_BY = "Kisne hataya: {by}"
ASK_WHAT_CHANGE = ("'{title}' mein kya badalna hai? Jaise:\n- kisko dena hai\n- kab tak karna hai\n"
                   "- quantity\n- ya kaam hata dena hai")
DONE_CHECK = "{assignee} ne kaha kaam ho gaya. Confirm karein?"
TASK_CLOSED = "Kaam poora ho gaya"
FLAGGED = "Owner ne is kaam par problem flag ki hai. Dekh lijiye."
NUDGE = "Is kaam ka deadline nikal gaya hai. Kya update hai?"
ESCALATE = "{assignee} se is kaam par koi update nahi aaya. Aap dekh lijiye."
TASK_ACCEPTED = "{assignee} ne kaam accept kar liya"
PROGRESS_UPDATE = "{assignee} ka update"
WORKER_SAID = "Unhone kaha: \"{text}\""
BLOCKED = "{assignee} is kaam par atak gaye hain"
BLOCKED_WHY = "Wajah: {detail}"
# The worker hears that their update was understood, and who was told.
WORKER_ACK = "Update mil gaya"
WORKER_ACK_TOLD = "{names} ko bata diya hai."
WORKER_ACK_PARTIAL = "Update mil gaya ({done} of {total}). Poora hone par bata dijiye."
ALREADY_DONE_PENDING = ("'{title}' pehle hi 'ho gaya' bataya ja chuka hai. {names} ke confirm ka intezaar hai.")

INFO_NOTICE ="Khabar: {text}"
INFO_CORRECTION = "Sudhar: {new}\nYeh pehle wali khabar ki jagah hai: {old}"
SAFETY_ALERT = "SAFETY ALERT ({category})\n{name} ({team}): {text}"
KEYWORD_CATEGORY = "safety keyword"
SAFETY_TOLD = "Bata diya gaya: {names}"
SAFETY_NOBODY = "Koi supervisor ya owner abhi bot se juda nahi hai. Turant khud kisi ko phone karke batayein."
UNKNOWN_SENDER = "Unregistered person"
PROCESSING_FAILED = "{name} ka ek message process nahi ho paya. Kripya khud dekh lijiye.{text}"
OBSERVATION = "{name} ne kaha: \"{text}\"\nKoi badlaav nahi kiya gaya."

GROUP_ANSWER = "{name}: {answer}"
GROUP_SEE_DM = "{name}, jawab aapko private message mein bheja hai."

DENIED ="Maaf kijiye, yeh jaankari main aapke saath share nahi kar sakta."
TEAM_TASKS_DENIED = ("Main aapko aapki team {own} ke kaam bata sakta hoon. Lekin aap {team} team mein "
                     "nahi hain, isliye {team} ki task list main aapko nahi de sakta. "
                     "Kya aapko apne kaam jaanne hain, ya {own} group ke saare kaam?")
TEAM_TASKS_DENIED_WORKER = ("Main aapko sirf aapki team ke kaam bata sakta hoon. Aap {team} team mein "
                            "nahi hain, isliye {team} ki task list main nahi de sakta. "
                            "Kya aapko apne kaam jaanne hain?")
NO_KNOWLEDGE ="Is baare mein mere paas koi confirmed jaankari nahi hai."
# Said the same whether or not another team holds such a record, so it reveals nothing (brief 3.3).
NO_KNOWLEDGE_IN_GROUP = ("Aap {role} hain, aur is group mein main sirf {teams} ki jaankari share karta hoon. "
                         "Usmein is baare mein kuch nahi hai. Agar aap kisi aur team mein bhi hain, to us team "
                         "ke group mein ya mujhse personal chat mein poochhiye.")
NO_KNOWLEDGE_FOR_ROLE = ("Aap {role} hain, aur aapki team ki jaankari mein is baare mein kuch nahi hai. Kisi aur "
                         "team ki jaankari sirf usi team ke log dekh sakte hain.")
# Only for someone who may see it themselves: the group may not, so it is not posted here.
ASK_IN_OWN_GROUP = ("Yeh jaankari {teams} ki hai, isliye is group mein share nahi karunga. Aap {teams} group "
                    "mein ya mujhse personal chat mein poochhiye.")
NO_TASKS = "Abhi koi kaam nahi chal raha hai."
NO_OPEN_TASKS = "Abhi koi kaam pending nahi hai. Saare kaam poore ho chuke hain."
TASK_LIST = "{summary}\n\n{groups}\n\nKisi kaam mein update ya badlaav chahiye to bas bata dijiye."
TASK_LIST_TITLE = "Kaam ki list ({count})"
TASK_LIST_PERSON = "{assignee} ({count}):\n{cards}"
TASK_LIST_ITEM = "{number}. {title}\n   Kab tak: {deadline}{late}\n   Status: {status}\n   Kisne diya: {assigner}, {given}"
TASK_LATE = " (deadline nikal gaya)"
# What the asker reads; qa.STATUS_WORDS is what the model reads.
STATUS_LABELS = {
    "confirmed": "Shuru nahi hua", "accepted": "Accept kiya, shuru nahi hua", "in_progress": "Chal raha hai",
    "blocked": "Atka hua", "done_pending": "Ho gaya, supervisor ka confirm baaki", "closed": "Poora ho gaya",
    "cancelled": "Hata diya gaya",
}
STATUS_WAITING = "Abhi kaam nahi bana, {approver} ke Confirm ka intezaar"
SOURCE_LINE = "\n\nSource: {sources}"
FILE_UNVERIFIED = " (abhi verify nahi hua)"
NO_ANSWER_IN_FILE = "Is file mein iska jawab nahi mila."
MEDIA_TOO_BIG = "Yeh file bahut badi hai. Chhoti file bhejein."
MEDIA_UNREADABLE = "Yeh samajh nahi aaya. Thoda saaf ya paas se dobara bhejein."
UPLOAD_NOT_ALLOWED = "Aapka dastavez supervisor ko dikhaya jayega."
# A worker's file goes to their supervisor, with the file, for approval.
DOC_APPROVAL_ASK = ("Approval chahiye: {worker} ne file bheji\n\nFile: {filename}\n{said}"
                    "Approve karne par file save hogi{share}.")
DOC_APPROVAL_SAID = "{worker} ne kaha: \"{text}\"\n"
DOC_APPROVAL_SHARE = " aur unka kaha hua kaam (jaise group mein bhejna) kiya jayega"
DOC_APPROVAL_FILE = "{worker} ki file: {filename}"
DOC_APPROVAL_SENT = "Aapki file {supervisor} ko approval ke liye bhej di gayi hai. Approve hone par aage bheji jayegi."
DOC_APPROVAL_MORE = "{worker} ne file '{filename}' ke baare mein kaha: \"{text}\""
DOC_APPROVAL_MORE_SENT = "Theek hai, yeh bhi {supervisor} ko bata diya. Approve hone par yahi kiya jayega."
DOC_APPROVED_WORKER = "{supervisor} ne aapki file '{filename}' approve kar di."
DOC_REJECTED_WORKER = "{supervisor} ne aapki file '{filename}' approve nahi ki."
DOC_APPROVAL_UNREADABLE = "File '{filename}' padhi nahi ja saki, isliye save nahi hui."
# A file from the company group, to go to a team's group: that team's supervisor approves.
DOC_SHARE_APPROVAL_ASK = ("Approval chahiye: {worker} file '{title}' {team} group mein bhejna chahte hain\n\n{said}"
                          "Approve karne par file {team} group mein bheji jayegi.")
DOC_SHARE_APPROVAL_SENT = "{team} group mein bhejne ke liye {supervisor} ka approval maanga hai. Approve hone par bheji jayegi."
DOC_SHARE_APPROVED_WORKER = "{supervisor} ne approve kar diya: '{title}' {team} group mein bhej di gayi."
DOC_SHARE_REJECTED_WORKER = "{supervisor} ne '{title}' {team} group mein bhejna approve nahi kiya."
DOC_SHARE_NO_APPROVER = "{team} group mein bhejne ke liye koi supervisor nahi mila, isliye nahi bheji."

DOC_DUPLICATE = "'{title}' (version {version}) pehle se save hai."
DOC_STORED = ("Document save ho gaya\n\nNaam: {title}\nVersion: {version}\nStatus: Unconfirmed\n"
              "Kin teams ke liye: {teams}{refused}\n\nVerify hone ke baad hi main is document se jawab dunga.")
DOC_REFUSED = "\n\nShare nahi kiya: {team}\nKyun: {why}"
DOC_REFUSED_WHY = ("Aap {team} ke {role} hain, supervisor nahi. {team} mein jaankari sirf {team} ke supervisor "
                   "ya owner share kar sakte hain.")
DOC_REFUSED_NOT_MEMBER = ("Aap {team} team mein nahi hain. {team} mein jaankari sirf {team} ke supervisor ya "
                          "owner share kar sakte hain.")
DOC_NO_TEAM = "koi team nahi (sirf aap aur owner)"
DOC_VERIFY_PROMPT = "'{title}' (version {version}) ko verified reference banayein?"
DOC_VERIFIED = ("Document verified\n\nNaam: {title}\nVersion: {version}\nKin teams ke liye: {teams}\n\n"
                "Ab main is document se jawab dunga.{groups}")
DOC_VERIFIED_GROUPS = " {groups} group mein bata diya gaya hai."
DOC_GROUP_NOTICE = ("Naya verified document\n\nNaam: {title}\nVersion: {version}\nShare kiya: {uploader}\n\n"
                    "Is document se jude sawaal mujhe mention karke poochhiye.")
DISCREPANCY = (
    "Antar mila: {name} ne kaha \"{claim}\", lekin verified jaankari hai: \"{verified}\" ({source}). "
    "Kuch badla nahi gaya. Agar badlaav sahi hai to naya dastavez verify karein."
)
TASK_FLAGGED_BY_DOC = "'{doc}' badal gaya hai. '{title}' par asar ho sakta hai, dekh lijiye."
REVIEW_EMPTY = "Review ke liye kuch pending nahi hai."
ROLLUP = "Aaj ka summary\n\nHo gaya ({done}):\n{done_list}\n\nBaaki ({pending}):\n{pending_list}\n\nAtke hue ({stuck}):\n{stuck_list}"
ROLLUP_LINE = "- {title} ({assignee})"
DIGEST = "Aaj ke kaam ({count}):\n\n{lines}"
DIGEST_LINE = "{number}. {title}\n   Kab tak: {deadline}{late}\n   Status: {status}"
ALREADY_HANDLED = "Ho chuka hai"
NOT_YOURS = "Yeh aapke liye nahi hai"
OK_TAP = "Ho gaya"

# ---- a worker's request about their task (can't do it, or another time) ----
# Same card as every task message; the header and the lines after it say what happened.
REQUEST_KIND_CANT = "Yeh kaam nahi kar payenge"
REQUEST_KIND_TIME = "Nayi deadline chahiye: {deadline}"
REQUEST_SAID = "Request: {request}\n{who} ne kaha: \"{text}\""
REQUEST_REASON = "Kaaran: {reason}"
REQUEST_SENT = ("Theek hai, aapki baat {supervisor} ko bhej di gayi hai. Unka jawab aate hi main aapko bata dunga.\n"
                "Tab tak kaam mein koi badlaav nahi hua hai.")
REQUEST_TO_SUPERVISOR = "{worker} ne apne kaam par request bheji hai"
REQUEST_ASK_SUPERVISOR = ("Abhi kaam mein koi badlaav nahi hua hai. Approve ya Decline karein. Kuch poochna "
                          "ya batana ho to yahin likh dijiye, main {worker} ko bhej dunga.")
REQUEST_WORKER_REPLY = "{worker} ka jawab aaya hai"
REQUEST_SUPERVISOR_SAYS = "{supervisor} ka message aapki request par"
REQUEST_SUPERVISOR_SAID = ("{supervisor} ne kaha: \"{text}\"\n\nAbhi faisla nahi hua, kaam mein koi badlaav nahi hua hai.\n"
                           "Jawab yahin likh dijiye, main {supervisor} ko bhej dunga.")
REQUEST_RELAYED = ("Theek hai, {worker} ko bhej diya:\n\"{text}\"\n\nJawab aate hi main aapko bata dunga. "
                   "Request abhi khuli hai, kaam mein koi badlaav nahi hua.")
REQUEST_RELAYED_TO_SUPERVISOR = ("Theek hai, aapka jawab {supervisor} ko bhej diya gaya hai. "
                                 "Unka faisla aane tak kaam mein koi badlaav nahi hua.")
REQUEST_APPROVED_WORKER = "{supervisor} ne aapki request approve kar di. Kaam badal gaya hai."
REQUEST_DECLINED_WORKER = "{supervisor} ne aapki request decline kar di. Kaam mein koi badlaav nahi hua, pehle jaisa hi karna hai."
REQUEST_APPROVED_NOTICE = "Kaam mein badlaav: {worker} ki request {supervisor} ne approve ki"
REQUEST_CHANGE_TIME = "Deadline {old} se badal kar {new}"
REQUEST_CHANGE_RELEASED = "{worker} ab yeh kaam nahi karenge, kaam hata diya gaya"
REQUEST_DONE_APPROVED = "Approve ho gaya, kaam badal diya gaya. {worker}, owner aur group ko bata diya gaya hai."
REQUEST_DONE_DECLINED = "Decline ho gaya, kaam mein koi badlaav nahi hua. {worker} ko bata diya gaya hai ki kaam pehle jaisa hi karna hai."

# ---- an answer from company knowledge: heading, points, source ----
ANSWER_HEADER = "Jawab: {topic}"
ANSWER_POINT = "• {point}"
REQUEST_KIND_QUANTITY = "Quantity badalni hai: {quantity}"
REQUEST_KIND_PERSON = "Kaam {name} ko dena hai"
REQUEST_CHANGE_QUANTITY = "Quantity {old} se badal kar {new}"
REQUEST_CHANGE_PERSON = "Kaam {worker} se {new} ko diya gaya"

# ---- a file shared into a team's group ----
DOC_SHARED_CARD = "Naya dastavez\n\nDastavez: {title} (version {version})\nKisne bheja: {sender}\nStatus: {status}"
DOC_SHARED_SAID = "{sender} ne kaha: \"{text}\""
DOC_STATUS_VERIFIED = "Verified"
DOC_STATUS_UNVERIFIED = "Abhi verify nahi hua"
DOC_SHARED_DONE = "Theek hai, '{title}' in groups mein bhej diya: {groups}"

# ---- another team's tasks asked in a group: answered by DM ----
TASKS_SENT_PRIVATELY_WORKER = ("{name}, aap {team} mein worker ho, isliye {team} ke kaam ki list aapko personally "
                               "bhej di hai. Yahan nahi bhej sakta, kyunki aap {team} ke supervisor nahi ho.")
TASKS_SENT_PRIVATELY = ("{name}, {team} ke kaam ki list aapko personally bhej di hai. Yeh group {team} ka nahi hai, "
                        "isliye yahan nahi dikha sakta.")
NO_TEAM_TASKS = "{team} mein abhi aapke dekhne layak koi kaam nahi hai."
DOC_NOTICE = ("Zaroori soochna: {heading}\n\n{points}\n\nKisne bheja: {sender}\n"
              "Source: {title} (version {version}), {status}")
ASK_WHICH_GROUP = ("'{title}' kis group mein bhejna hai: {options}?\n"
                   "Aur bhejte waqt kya bolna hai, woh bhi bata dijiye (jaise: \"important dates bata do\").")
DOC_SHARE_NO_TEAM = "Aap kisi team ke supervisor nahi hain, isliye main yeh dastavez kisi group mein nahi bhej sakta."
DOC_SHARE_REFUSED = "Kuch groups mein nahi bheja:{reasons}"
CANNOT_ASSIGN = ("Aap kisi team ke supervisor nahi hain, sirf worker hain, isliye main yeh kaam assign nahi kar "
                 "sakta. Aapka message supervisor ko dikha diya gaya hai.")
NO_ROLE = ("Aapka abhi koi role assigned nahi hai. Admin se bolkar worker ya supervisor mein se koi role "
           "assign karwa lijiye, uske baad main aapki madad kar paunga.")

# ---- a message from anyone to another team's group, sent with no approval ----
TEAM_MESSAGE = "Sandesh: {team} ke liye\n\nKisne bheja: {sender} ({from_team})\n\n{text}"
TEAM_MESSAGE_SENT = "Theek hai, aapka message in groups mein bhej diya: {groups}\n\n\"{text}\""
TEAM_MESSAGE_CORRECTED = "Theek hai, sudhar un groups mein bhej diya jahan pehla message gaya tha."
ASK_WHICH_TEAM_MESSAGE = "Yeh message kis team ke group mein bhejna hai: {options}? Team ka naam likh kar dobara bhejiye."
