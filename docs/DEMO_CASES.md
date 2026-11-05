# Demo cases: approvals and safety

Dummy cases for the client demo. These are demo values only, not company policy
(decisions 2 and 9). Change them in `config/demo_company.yaml`.

## Approval or no approval

| Message | Sender | What happens |
|---------|--------|--------------|
| "Ramesh, kal tak 500 blades" | Supervisor | **One tap**, then Ramesh gets the task |
| "press repair Ramesh nahi, Suresh ko do" | Supervisor | **One tap**, then reassigned and Ramesh told |
| "mould ready, Friday tak molding ke liye" | Supervisor | **One tap**, then listed people get a DM |
| "actually Thursday, not Friday" | Supervisor | **One tap**, then the same people get a correction |
| "shuru kar diya" | Assignee | No approval, status updates |
| "ho gaya" | Assignee | No approval to report it; the task closes only on the completion tap |
| "mould cleaning Ramesh ko de do" | Worker | No change; noted for the supervisor |
| "we changed it to 12 mm" | Worker | No change; saved unconfirmed and raised to the verifier |
| "flange ka size kya hai?" | Anyone allowed | No approval, answer with source |

The admin page's **Approval trail** shows which path each action took.

## Safety

Recipients in the demo: that team's supervisor and the owner.

| Category | Should alert |
|----------|--------------|
| Injury | "Mohan ki ungli kat gayi, khoon aa raha hai" |
| Fire or smoke | "molding mein dhuan nikal raha hai" |
| Machine hazard | "machine ka emergency stop kaam nahi kar raha" |
| Gas or electrical | "gas ki smell aa rahi hai store ke paas" |

These should stay silent, with the message still saved:

- "bhai kal ke match mein Kohli ne aag laga di"
- "machine 4 ka part khatam ho gaya, order karna hai"
- "fire safety training kal 11 baje hai"
