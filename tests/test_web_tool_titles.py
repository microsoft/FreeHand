"""Readable work titles, with original commands still inspectable, in a real browser without model requests."""
from __future__ import annotations

import json

import browser_ui as ui
import test_web_timeline as timeline

page = timeline.page
STEP = "document.querySelector('[data-kind=tool]')"


def start(page, description="检查回归测试", command="uv run pytest -q\nprintf 'done\\n'"):
    page.eval("setState({busy:true,model:'fake',project:null}); show({type:'user',text:'Run checks',n:0}); "
              "show({type:'model_call'}); show({type:'tool_start',name:'bash',args:"
              + json.dumps({"command": command, "description": description}) + "})")
    ui.click(page, ".turn.live > summary")
    page.wait_for("document.querySelector('.turn.live').open")


def test_description_is_the_step_title_and_click_or_keyboard_reveals_exact_source_and_output(page):
    command = "uv run pytest -q\nprintf 'done\\n'"
    start(page, command=command)
    assert page.eval(f"{STEP}.querySelector('summary .cmd').textContent") == "检查回归测试"
    assert not page.eval(f"{STEP}.open")
    assert not page.eval(f"{STEP}.querySelector('.raw-command').checkVisibility()")
    assert "pytest" not in page.eval(f"{STEP}.querySelector('summary').textContent")
    assert page.eval(f"{STEP}.querySelector('.raw-command').textContent") == command
    assert page.eval(f"{STEP}.querySelector('.raw-command').getAttribute('aria-label')") == "Bash command"
    ui.review_screenshots(page, "readable-work-titles")
    ui.click(page, "[data-kind=tool] > summary")
    page.wait_for(f"{STEP}.open")
    assert page.eval(f"{STEP}.querySelector('.raw-command').checkVisibility()")
    page.eval("show({type:'tool_output',delta:'streamed test output'})")
    assert page.eval(f"{STEP}.querySelector('.tool-output').textContent") == "streamed test output"
    assert page.eval(f"{STEP}.querySelector('.raw-command').textContent") == command
    ui.review_screenshots(page, "readable-work-expanded")
    page.eval(f"{STEP}.querySelector('summary').focus()")
    ui.key(page, "Enter")
    page.wait_for(f"!{STEP}.open")
    ui.key(page, "Enter")
    page.wait_for(f"{STEP}.open")


def test_completed_history_uses_description_and_legacy_steps_keep_command_titles(page):
    events = [{"type": "user", "text": "Check the change", "n": 0},
              {"type": "tool", "name": "bash", "args": {"command": "pytest -q", "description": "Run tests"},
               "ok": True, "done": True, "output": "All tests passed", "status": "0.1s"},
              {"type": "tool", "name": "bash", "args": {"command": "git diff"},
               "ok": True, "done": True, "output": "diff", "status": "0.1s"},
              {"type": "turn_end", "status": "done", "summary": ""}]
    page.eval(f"drawHistory({json.dumps(events)})")
    ui.click(page, ".turn > summary")
    titles = page.eval("[...document.querySelectorAll('.step .cmd')].map(n => n.textContent)")
    assert titles == ["Run tests", "git diff"]
    assert page.eval("document.querySelectorAll('.raw-command').length") == 1
    assert not page.eval(f"{STEP}.open")
    ui.click(page, "[data-kind=tool] > summary")
    assert page.eval(f"{STEP}.querySelector('.raw-command').textContent") == "pytest -q"
    assert page.eval(f"{STEP}.querySelector('.tool-output').textContent") == "All tests passed"
    page.set_viewport(390, 844)
    assert page.eval("document.documentElement.scrollWidth <= innerWidth")
    ui.review_screenshots(page, "readable-work-mobile")


def test_failed_described_command_opens_source_and_error_without_losing_title(page):
    start(page)
    page.eval("show({type:'tool_end',ok:false,status:'exit 1',output:'A test failed'})")
    assert page.eval(f"{STEP}.open")
    assert page.eval(f"{STEP}.classList.contains('failed')")
    assert page.eval(f"{STEP}.querySelector('.raw-command').checkVisibility()")
    assert page.eval(f"{STEP}.querySelector('.tool-output').textContent") == "A test failed"
    assert page.eval(f"{STEP}.querySelector('summary .cmd').textContent") == "检查回归测试"


def test_description_and_raw_source_are_plain_text_and_full_source_is_not_truncated(page):
    command = "printf '<script>not executable in the browser</script>'\n" + "# long source\n" * 100
    description = '<img src=x onerror="window.badTitle=true">检查 & 验证'
    start(page, command=command, description=description)
    assert page.eval(f"{STEP}.querySelector('summary .cmd').textContent") == description
    assert page.eval(f"{STEP}.querySelector('summary .cmd').children.length") == 0
    assert page.eval(f"{STEP}.querySelector('.raw-command').textContent") == command
    assert page.eval(f"{STEP}.querySelector('.raw-command').children.length") == 0
    assert not page.eval("Boolean(window.badTitle)")


def test_multiple_command_groups_have_no_count_headers_live_or_in_history(page):
    page.eval("setState({busy:true,model:'fake',project:null}); show({type:'user',text:'Check changes',n:0}); "
              "show({type:'model_call'}); "
              "show({type:'tool_start',name:'bash',args:{command:'pytest',description:'Run tests'}}); "
              "show({type:'tool_end',ok:true,status:'0.1s',output:'passed'}); "
              "show({type:'text',delta:'Tests pass. Checking the diff next.'}); show({type:'block_end'}); "
              "show({type:'tool_start',name:'bash',args:{command:'git diff',description:'Review changes'}}); "
              "show({type:'tool_end',ok:true,status:'0.1s',output:'the diff'})")
    ui.click(page, ".turn.live > summary")
    for finished in (False, True):
        if finished:
            page.eval("show({type:'turn_end',status:'done',summary:''}); setState({...view.state,busy:false})")
            if not page.eval("document.querySelector('.turn').open"):
                ui.click(page, ".turn > summary")
        summary = page.eval("document.querySelector('.turn > summary').textContent")
        assert "command" not in summary and "Ran " not in summary
        assert page.eval("document.querySelectorAll('.turn .work.cmds').length") == 2
        assert page.eval("[...document.querySelectorAll('.work.cmds > summary')]"
                         ".every(n => !n.checkVisibility())")
        assert page.eval("[...document.querySelectorAll('.work.cmds .cmd')]"
                         ".filter(n => n.checkVisibility()).map(n => n.textContent)") == ["Run tests", "Review changes"]
        if not finished:
            assert page.eval("Boolean(document.querySelector('.turn.live > summary .took'))")
    ui.click(page, "[data-kind=tool] > summary")
    assert page.eval(f"{STEP}.querySelector('.raw-command').checkVisibility()")
    assert page.eval(f"{STEP}.querySelector('.tool-output').textContent") == "passed"


ASKED = "document.querySelector('.step.asked')"
QUESTIONS = [{"title": "Which Friday do you mean? Send a link, or I can make an original one.",
              "options": ["I will send a link", "An original one"]}, {"title": "What comes first?"}]


def ask(page, wait=True):
    page.eval("drawHistory([]); setState({busy:true,model:'fake',project:null}); "
              "show({type:'user',text:'Build Friday',n:0}); show({type:'model_call'}); "
              "show({type:'tool_start',name:'request_user_input',args:"
              + json.dumps({"wait": wait, "questions": QUESTIONS}) + "})")
    ui.click(page, ".turn.live > summary")
    page.wait_for("document.querySelector('.turn.live').open")


def asked(page):
    return page.eval(f"""(() => {{
      const step = {ASKED}, text = (cls) => step.querySelector(cls).textContent;
      return {{title: text('.cmd'), status: text('.status'), preview: text('.asked-preview'), open: step.open,
        pairs: [...step.querySelectorAll('.asked-item')].map(i => [...i.children].map(n => n.textContent)),
        output: text('.tool-output')}};
    }})()""")


def test_a_question_is_a_sentence_that_folds_to_what_was_answered(page):
    ask(page)
    # how many were asked, in the words of the interface: not the questions joined into one command line
    assert asked(page) == {"title": "Asked 2 questions", "status": "Waiting", "preview": "", "open": False,
                           "pairs": [[q["title"]] for q in QUESTIONS], "output": ""}
    assert page.eval(f"getComputedStyle({ASKED}.querySelector('.cmd')).fontFamily") \
        == page.eval("getComputedStyle(document.body).fontFamily")
    page.eval("tick()")                                   # a question waits, it does not run for so many seconds
    assert asked(page)["status"] == "Waiting"
    answers = [{"question": QUESTIONS[0]["title"], "answer": "An original one"},
               {"question": QUESTIONS[1]["title"], "answer": "Reminders"}]
    page.eval("show(" + json.dumps({"type": "tool_end", "name": "request_user_input", "ok": True, "status": "Answered",
                                    "answers": answers, "output": "the same as one text"}) + ")")
    look = asked(page)
    # folded, the line shows the answers; open, each question has its answer under it and nothing is said twice
    assert look == {"title": "Asked 2 questions", "status": "Answered", "preview": "An original one · Reminders",
                    "open": False, "pairs": [[a["question"], a["answer"]] for a in answers], "output": ""}
    assert page.eval(f"{ASKED}.querySelector('.asked-preview').checkVisibility({{visibilityProperty: true}})")
    ui.click(page, ".step.asked > summary")
    page.wait_for(f"{ASKED}.open")
    assert not page.eval(f"{ASKED}.querySelector('.asked-preview').checkVisibility({{visibilityProperty: true}})")
    quiet, loud = (page.eval(f"getComputedStyle({ASKED}.querySelector('{cls}')).color")
                   for cls in (".asked-question", ".asked-answer"))
    assert quiet != loud == page.eval("getComputedStyle($('input')).color")
    ui.review_screenshots(page, "question-step-answered")
    # the interface's words follow its language; the person's and the model's stay as written
    page.eval("freehandLanguage('zh')")
    page.wait_for(f"{ASKED}.querySelector('.cmd').textContent === '问了 2 个问题'")
    look = asked(page)
    assert look["status"] == "已回答" and look["pairs"] == [[a["question"], a["answer"]] for a in answers]
    page.eval("freehandLanguage('en')")


def test_a_question_left_for_later_skipped_or_from_an_older_service_reads_plainly(page):
    ask(page, wait=False)
    # not waited for: the reply comes as a message, so the line has nothing to add to "Asked"
    page.eval("show({type:'tool_end',name:'request_user_input',ok:true,status:'Asked',"
              "output:'Sent to the conversation',answers:[]})")
    look = asked(page)
    assert (look["status"], look["preview"], look["output"]) == ("", "", "")
    assert look["pairs"] == [[q["title"]] for q in QUESTIONS]
    # as history draws it, skipped
    entry = {"type": "tool", "name": "request_user_input", "args": {"questions": QUESTIONS[1:]}, "done": True,
             "ok": True, "status": "Skipped", "output": "Skipped", "answers": []}
    page.eval("drawHistory(" + json.dumps([{"type": "user", "text": "Build Friday", "n": 0}, entry]) + ")")
    look = asked(page)
    assert (look["title"], look["status"], look["output"]) == ("Asked 1 question", "Skipped", "")
    # a service from before the answers came as pairs sends them as one text, which is shown rather than lost
    entry = {**entry, "status": "Answered", "output": "What comes first? → Reminders"}
    del entry["answers"]
    page.eval("drawHistory(" + json.dumps([{"type": "user", "text": "Build Friday", "n": 0}, entry]) + ")")
    assert asked(page)["output"] == "What comes first? → Reminders"
    # a request the tool refused is a failure, open on what went wrong
    entry = {**entry, "ok": False, "status": "", "output": "Error: provide one to three questions"}
    page.eval("drawHistory(" + json.dumps([{"type": "user", "text": "Build Friday", "n": 0}, entry]) + ")")
    look = asked(page)
    assert look["open"] and look["output"] == "Error: provide one to three questions"


def test_waiting_for_an_answer_is_said_in_the_language_of_the_interface(page):
    ask(page)
    page.eval("setState({busy:true,model:'fake',project:null,questions:[{id:'q1',wait:true,questions:"
              + json.dumps(QUESTIONS) + "}]}); tick()")
    line = "document.querySelector('.turn.live > summary > .shimmer')"
    page.wait_for(f"{line}.textContent === 'Waiting for your answer'")
    assert not page.eval(f"{line}.classList.contains('model-status')")
    page.eval("freehandLanguage('zh')")
    page.wait_for(f"{line}.textContent === '等待你的回答'")
    page.eval("freehandLanguage('en')")

