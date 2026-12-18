---
name: dead-end
description: Step out of a dead end in py-transcript-service instead of trying another fix. Use when the same symptom is reported again after its fix, the same place is edited a third time or an own change is reverted, three attempts at one problem have failed, Nikita's replies grow shorter and sharper, or he says "stop, meta-position". When the work is in another of the platform's repositories, it hands over to that repository's copy.
---

# Dead end

**Which repository.** A cloud session may hold several repositories (the monolith, Meet,
Transcript), each with a skill of this name, and only one of them loads. So first find the
repository the work is in: the one the arguments, the ticket or Nikita's request names;
otherwise the repository of the working directory (`git rev-parse --show-toplevel`);
otherwise the one directly under the working directory whose branch has changes against
`origin/main`. When none fits, or more than one, ask Nikita which. When that repository's
`.claude/skills/dead-end/SKILL.md` is not this file (`${CLAUDE_SKILL_DIR}/SKILL.md`), this is
another project's copy: read that file and follow it instead, with the same arguments,
skipping its own "Which repository" paragraph; its `${CLAUDE_SKILL_DIR}` and relative links
mean that file's folder. Otherwise go on, with every command run in that repository (`cd`
there first) and every path under it.

Stop editing and step into the meta-position (systems thinking, Weinberg). The object is
the process of the search, not the person.

1. Write down what is verified by a fact, what is refuted, and what is only assumed.
2. Draw the dead end as a diagram of cause and effect, three to six nodes, and name the
   reinforcing loop: failed attempts anchoring the context; shorter messages → fewer facts →
   more guessing; a patch on the symptom instead of a diagnosis.
3. Find the assumption every failed attempt shares, and test it first, by the cheapest
   measurement.
4. Tell the two cases apart: knowledge not engaged — restate the task from scratch; a fact
   missing — observe it (a log, a query, the source, the documentation, or a temporary test
   that measures what the code does and is deleted after). Neither is cured by another
   guess.
5. If the context is poisoned with attempts, hand the task to a fresh agent, or propose a new
   session, with the facts from step 1 only — no history of attempts, no own hypotheses.
6. Show Nikita, in three lines: the loop, the shared assumption, the next step.
