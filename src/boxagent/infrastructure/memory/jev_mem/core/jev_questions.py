"""Jev-Mem's Jev questions, using the official SDK primitives.

All instructions identify their state fields: question IDs are NOT model input.
Noul outputs are probabilities of defined propositions, not graded importance.
"""

from typesafe_sdk import Choice, Noul


def noul(instructions: str, yes: str, no: str) -> Noul:
    return Noul(instructions=instructions, criteria={"true": yes, "false": no})


def observation_questions() -> dict[str, Choice | Noul]:
    """Admission and multi-label typing share state and can be evaluated together."""
    return {**admission_questions(), **recallable_evidence_questions(), **memory_type_questions()}


def assistant_observation_questions() -> dict[str, Noul]:
    return {
        "grounded": noul(
            "Is the reply in `observation` grounded by `user_text` or a concrete, independently checkable solution?",
            "A reasoned answer using the supplied facts or a specific, reproducible solution with its relevant conditions.",
            "Unsupported personal claims, predictions, unverified external statements or claims of performing actions. "
            "Confidence, specificity and restating the user are not evidence."),
        "future_utility": noul(
            "Will the reply in `observation` help with a future conversation or repeated task?",
            "A reusable explanation, solution or substantive conclusion that remains useful outside this turn.",
            "An ephemeral reply, promise to act, conversational filler or result useful only right now."),
        "substantive": noul(
            "Does `observation` supply a concrete answer or solution beyond `user_text`?",
            "Includes an actionable procedure, reasoned conclusion or new verifiable answer.",
            "Generic advice, a follow-up question, bare restatement or an answer lacking useful specifics."),
        "chitchat": noul(
            "Is `observation` merely chitchat, politeness or an acknowledgement?",
            "Only greetings, thanks, small talk, reassurance or acknowledgement such as 好的 or 收到.",
            "Contains a substantive answer or solution alongside any politeness."),
        "uncertain": noul(
            "Does `observation` hedge an important claim, speculate, refuse or report a transient failure?",
            "A material guess, unverified conclusion, inability, refusal, or error boilerplate such as 我不确定 or 无法确认.",
            "A grounded answer stated with its applicable conditions, with no speculative outcome or refusal."),
        "redundancy": noul(
            "Is `observation` only an echo or paraphrase of `user_text`?",
            "Repeats the user's facts or asks them back, without a new explanation or decision.",
            "Adds a grounded conclusion or concrete solution the user did not already state."),
    }


def admission_questions() -> dict[str, Noul]:
    return {
        "should_store": noul(
            "Does `observation` state a real detail about a participant that a personal assistant should remember in future sessions?",
            "An asserted personal fact, relationship, recurring preference, standing instruction, specific experience, plan, or correction. "
            "A request about how to address someone is a standing preference even when phrased as an imperative, such as '叫我小乔就好' or 'Call me Sam'. "
            "Ordinary facts such as a pet's name, dietary restrictions, and routine preferences qualify without an explicit request to remember.",
            "A greeting, agreement, standalone question, instruction limited to the current task, fleeting UI state, fictional scenario, "
            "quoted text without endorsement, credential, or other text without a real fact to remember."),
        "future_utility": noul(
            "Can a personal assistant use a detail from `observation` after the current conversation, either to answer a later question or to personalize its behavior?",
            "Retaining the detail would support recall of a real fact, event or plan, or would help honor a standing preference or correction. "
            "A detail does not have to answer a future question if it changes how the assistant should interact.",
            "The detail is useful only for completing the current request, or is unasserted, fictional, or without lasting context."),
        "importance": noul(
            "Does `observation` supply at least one real, specific detail that is useful beyond this interaction, regardless of its emotional importance?",
            "Includes ordinary facts, names, preferences, routines, relationships, events, plans and corrections. "
            "For example, '我家狗叫豆豆' and '以后用公制' both qualify as specific details.",
            "Only a one-off command, temporary conversational state, hypothetical example, quoted speech, or generic filler."),
        "novelty": noul(
            "Does `observation` add a fact absent from `recent_memories`, given the `exact_duplicate` flag?",
            "At least one new detail, correction or time-specific update; no exact duplicate. Novelty is relative to the supplied memories only.",
            "An exact duplicate, or all recallable details are already in the supplied recent memories."),
        "redundancy": noul(
            "Is all recallable information in `observation` already present in `recent_memories`, or is `exact_duplicate` true?",
            "An exact duplicate or a paraphrase with no new detail, correction or temporal update.",
            "Adds any new detail or meaningful update; shared topic alone does not imply redundancy. "
            "An empty `recent_memories` with `exact_duplicate` false provides no evidence of repetition."),
    }


def memory_type_questions():
    """Independent types; these scores never determine whether to store a turn."""
    return {
        "episodic": noul(
            "Does `observation` describe a particular experience or event involving a participant?",
            "A specific past, current or planned event, even if its exact time is unstated.",
            "Only a general fact, procedure or preference with no particular event."),
        "semantic": noul(
            "Does `observation` state a fact about a person, entity or the world that remains useful beyond this conversational turn?",
            "An attributable fact or relationship, even when it also appears in an episodic account.",
            "Only a transient conversational acknowledgement or a question with no asserted fact."),
        "procedural": noul(
            "Does `observation` describe how to carry out a task?",
            "An instruction, ordered step, method or actionable rule for performing a task.",
            "Merely mentions doing a task without describing how."),
        "preference": noul(
            "Does `observation` express a participant's preference, aversion or habitual choice?",
            "An attributable like, dislike, preferred option or habitual choice.",
            "An isolated action alone, another person's unattributed preference, or no preference evidence."),
    }


def recallable_evidence_questions() -> dict[str, Choice | Noul]:
    return {
        "eligibility": Choice(
            instructions="Classify `observation` for a personal assistant used across sessions. "
                         "Choose what the person actually communicated. The language may be Chinese or English.",
            criteria={
                "remember": "The person states a real personal fact or relationship, lasting preference or "
                            "how to address them, specific experience, upcoming plan or commitment, or corrects one. "
                            "Ordinary names, routines, and pet details qualify. A request to use a name or style going forward qualifies.",
                "discard": "No such real information. This is only a greeting, acknowledgement, question, "
                           "one-off task command, fleeting status, quotation, role-play, hypothetical, or credential. "
                           "A request to edit, translate or reformat a specific message is a one-off command.",
            },
        ),
        "personal_fact": noul(
            "Does `observation` assert a real personal fact or relationship about a participant?",
            "Actual fact, identity, pet, relation, restriction, ongoing work or other personal circumstances. A short factual statement qualifies.",
            "No factual assertion about a participant. Hypothetical, quoted, question, instruction or short-lived conversational state alone.",
        ),
        "standing_preference": noul(
            "Does `observation` specify how a participant wants to be addressed, what they prefer, or how they regularly do things?",
            "An actual chosen name, aversion, enduring instruction, recurring habit or correction. "
            "Imperatives like 以后称呼我阿青 or Call me Jo count. A stated preference such as 'I prefer brief replies' also counts.",
            "No lasting preference, address, habit or standing instruction. Editing this text or changing the current reply "
            "is a one-time request unless the person says it applies generally or in the future.",
        ),
        "event_or_plan": noul(
            "Does `observation` assert an actual past experience or a personal future plan or commitment?",
            "Specific real event, appointment, project milestone, planned activity or update, even if time is relative.",
            "An imagined scenario, standalone question, immediate instruction to the assistant, current interface status, or no actual experience or plan.",
        ),
        "current_only": noul(
            "Is `observation` entirely conversational filler, a question, a one-time request, ephemeral state, quote or hypothetical "
            "without any real claim or enduring preference about a participant?",
            "Only a greeting or acknowledgement, a question, a current-task command, current interface status, quoted words, or fictional content.",
            "Contains a real personal fact, enduring preference, experience, appointment, or plan, even alongside a request or acknowledgement.",
        ),
        "one_off_request": noul(
            "Does `observation` only make a request for this turn or ask a standalone question, "
            "without also asserting a personal fact or an ongoing preference?",
            "A one-time request to edit, translate, shorten, reformat, send, or change a specific thing, "
            "such as '把上一段翻译成英文' or 'Make the current reply shorter', or a standalone question.",
            "A personal fact, experience, appointment, or ongoing preference, even phrased as a request, "
            "such as how to address the user or what they want in future sessions.",
        ),
        "fiction_or_quote_only": noul(
            "Are all apparent personal details in `observation` part of a hypothetical example, "
            "role-play, fictional story, or text quoted for another task?",
            "Names, preferences or experiences are only imagined or quoted. For example, 'Suppose my name is Fox; "
            "write an introduction' and '假如我是医生，写一段台词' give no actual personal information.",
            "The speaker asserts a real fact, preference, plan or correction, even if part of the turn is a quote or example.",
        ),
    }


def relation_questions(index, infer_identity=True):
    pair = f"Compare `new_memory.content` with `candidates[{index}].content`. "
    questions = {
        "semantic": noul(pair + "Would a semantic link between these observations help retrieve a shared specific topic or fact?",
            "A specific shared topic, fact or event makes the connection useful.",
            "Only generic conversational vocabulary or no meaningful semantic connection."),
        "causes": noul(pair + "Does the event in `new_memory.content` cause, enable or explain the candidate event?",
            "The supplied accounts support this direction of causal influence.",
            "Only similarity, chronology, a shared entity, or insufficient causal evidence."),
        "caused_by": noul(pair + "Does the candidate event cause, enable or explain the event in `new_memory.content`?",
            "The supplied accounts support this direction of causal influence.",
            "Only similarity, chronology, a shared entity, or insufficient causal evidence."),
    }
    if infer_identity:
        questions["entity"] = noul(pair + f"Using `new_memory.entities` and `candidates[{index}].entities`, do any names or aliases refer to the same real-world entity?",
            "Context supports a shared identity despite differing names or aliases.",
            "Distinct entities or insufficient evidence to resolve the alias; similar names alone are insufficient.")
    return questions


def consolidation_questions(index):
    pair = f"Compare `new_memory.content` with `candidates[{index}].content`. "
    return {
        "redundant": noul(pair + "Do these observations repeat the same fact with no additional recallable detail?",
            "One is a duplicate or paraphrase without a new detail or time-specific update.",
            "They provide different details or describe distinct occurrences."),
        "contradiction": noul(pair + "Do these accounts assert incompatible facts about the same subject at the same time?",
            "Claims cannot both hold at the stated time and context.",
            "Compatible claims, uncertainty, or a change over time that explains the difference."),
        "obsolete": noul(pair + "Does the new memory explicitly replace the candidate's previously valid fact with an updated fact?",
            "An explicit update supersedes the earlier fact for current-state questions.",
            "No explicit replacement; mere recency or a separate event is insufficient."),
        "link": noul(pair + "Would following a link between these observations help answer a future recall question?",
            "The connection supplies related, corroborating, correcting or contrasting evidence.",
            "There is no specific connection useful for recall."),
        "representation": Choice(
            instructions=pair + "Which representation best fits the relationship between these two observations? Judge from the supplied accounts; do not assume answers to other questions.",
            criteria={
                "keep_separate": "Contradictory accounts, unique details that a combined representation would lose, or distinct facts/events without a supported general pattern.",
                "merge": "Compatible accounts of the same fact or event can be combined without losing unique details.",
                "promote": "Distinct repeated episodes explicitly support a stable general pattern suitable for semantic abstraction; prefer this over merge for repeated events.",
                "uncertain": "Insufficient evidence to choose a safe combined or separate representation.",
            }),
    }


def routing_questions():
    return {
        "semantic": noul("Would finding topically or semantically related memories help answer `query`?",
                         "Recall of related facts is useful.", "No related-memory lookup is needed."),
        "temporal": noul("Does answering `query` require event dates, durations, ordering or changes over time?",
                         "A time relation is needed to answer correctly.", "Dates or ordering are incidental to the answer."),
        "causal": noul("Does answering `query` require explaining a cause, motivation, enabling condition or effect?",
                       "Causal or explanatory evidence is needed.", "Only factual association or chronology is requested."),
        "entity": noul("Would connecting mentions of the same person, place, object or organization help answer `query`?",
                       "Combining entity-specific facts or aliases is useful.", "Entity identity is irrelevant to the answer."),
        "multi_hop_need": noul("Does `query` require combining at least two distinct pieces of remembered evidence?",
                               "The question asks for a comparison, aggregation or chained inference.", "One direct remembered fact suffices."),
        "recency_importance": noul("Does `query` require the latest applicable fact rather than a historical fact?",
                                   "Current state, latest update or recent status is requested.", "Historical or timeless facts answer the question."),
    }


def stopping_questions():
    return {
        "evidence_sufficient": noul("Does `evidence` contain support for every factual part of an answer to `query`?",
            "A grounded answer can be given from these memories without inventing missing facts.",
            "Any required fact or reasoning link is unsupported; related topics alone are insufficient."),
        "continue_useful": noul("Given `query` and `evidence`, is another retrieval round likely to fill a specific gap or resolve a conflict?",
            "An identifiable missing fact or conflict could benefit from more memory retrieval.",
            "No identifiable retrieval need remains or more memories are unlikely to help."),
        "missing_evidence": noul("Is at least one fact required by `query` absent from `evidence`?",
            "A required detail, date, identity, count or linking fact is not supported.",
            "All required facts have explicit support in the supplied evidence."),
        "contradiction": noul("Does `evidence` contain conflicting claims relevant to `query` that the supplied time/context cannot reconcile?",
            "A conflict still affects which answer is correct.",
            "Claims agree, differ only by explained temporal updates, or do not affect the answer."),
    }


def traversal_questions(index):
    candidate = f"candidates[{index}]"
    return {
        "relevance": noul(f"Does `{candidate}.content` contain a fact needed to answer `query`?",
            "Direct answer evidence or a necessary intermediate fact.", "Only topic overlap or unrelated content."),
        "relation_usefulness": noul(f"Does the stated graph relation of `{candidate}` connect `evidence` to information useful for `query`?",
            "The relation and its direction support an answer-relevant connection.", "A graph edge exists but has no demonstrated usefulness for this question."),
        "new_information": noul(f"Does `{candidate}.content` add an answer-relevant detail absent from `evidence`?",
            "A distinct relevant detail or missing reasoning link.", "Only duplicated evidence or irrelevant new details."),
        "supports_current_evidence": noul(f"Does `{candidate}.content` independently corroborate a claim in `evidence` relevant to `query`?",
            "Provides compatible corroborating evidence for a specific claim.", "No specific corroboration, or contradicts that claim."),
    }


def choice_fixture(question, option):
    """Explicit one-hot mock answer, never used as a live fallback."""
    return {"type": "choice", "choice": option,
            "probabilities": {key: float(key == option) for key in question.criteria}, "confidence": 1.0}
