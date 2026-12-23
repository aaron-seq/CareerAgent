/**
 * Content script: fill visible form fields from the saved profile.
 *
 * Runs only when the user triggers it (message from the popup). It fills
 * identity fields, answers screening questions the candidate has answered
 * (text inputs, textareas, <select>s, yes/no radio groups), attaches the
 * resume to the resume upload, and outlines every recognised question it
 * could NOT answer in amber so the human answers it. It dispatches
 * input/change events so React-based ATS forms register the change.
 *
 * It NEVER clicks submit -- the human reviews and submits.
 */

'use strict';

/* global CareerAgentFieldMapping, chrome, DataTransfer, File */

const FILLED_OUTLINE = '2px solid #4caf50';
const NEEDS_YOU_OUTLINE = '2px solid #f59e0b';

// What a person can read: innerText leaves out hidden error and hint nodes. A
// wholly hidden label still names its field, so fall back to its text.
function textOf(node) {
  return node ? (node.innerText || node.textContent || '').trim() : '';
}

function referencedTexts(el, attribute) {
  return (el.getAttribute(attribute) || '')
    .split(/\s+/)
    .map((id) => (id ? textOf(document.getElementById(id)) : ''))
    .filter(Boolean);
}

function enclosingGroups(el) {
  const groups = [];
  for (let node = el.parentElement; node; node = node.parentElement) {
    if (node.tagName === 'FIELDSET' || /^(?:group|radiogroup)$/.test(node.getAttribute('role'))) groups.push(node);
  }
  return groups;
}

function ariaNames(el) {
  return [el.getAttribute('aria-label') || '', ...referencedTexts(el, 'aria-labelledby')].filter(Boolean);
}

/** Legends and labels of the groups around an element: "Reference 1". */
function groupTexts(el) {
  return enclosingGroups(el)
    .flatMap((node) => [
      node.tagName === 'FIELDSET' ? textOf(node.querySelector('legend')) : '',
      ...ariaNames(node),
    ])
    .filter(Boolean);
}

/**
 * The heading a field sits under, plus the short unlabelled text between them:
 * many forms title a section with a plain <div> or an unbound <label>. Earlier
 * blocks that hold their own fields or labels say nothing about this one.
 */
function titlesAbove(el) {
  const headings = 'h1, h2, h3, h4, h5, h6, [role=heading]';
  const cell = el.closest('td');
  const column = cell?.closest('table')?.tHead?.rows[0]?.cells[cell.cellIndex];
  const titles = column ? [textOf(column)] : [];
  for (let node = el; node; node = node.parentElement) {
    if (node.tagName === 'SECTION' || node.getAttribute('role') === 'region') titles.push(...ariaNames(node));
    for (let prev = node.previousElementSibling; prev; prev = prev.previousElementSibling) {
      if (prev.matches(headings)) return { heading: textOf(prev), titles };
      const next = prev.nextElementSibling;
      const titleLabel = prev.matches('label') && !prev.control && next && next.querySelector('label');
      if (!titleLabel && prev.matches('input, select, textarea, label')) continue;
      if (prev.querySelector('input, select, textarea, label')) continue;
      const nested = prev.querySelectorAll(headings);
      if (nested.length) return { heading: textOf(nested[nested.length - 1]), titles };
      if ((prev.textContent || '').length <= 80) titles.push(textOf(prev));
    }
  }
  return { heading: '', titles };
}

function describeField(el) {
  const label = Array.from(el.labels || [])
    // A label wrapped around a select also contains its option texts.
    .map((node) => (el.tagName === 'SELECT' ? textOf(node).replace(textOf(el), ' ') : textOf(node)))
    .join(' ')
    .trim();
  const labelledBy = referencedTexts(el, 'aria-labelledby');
  return {
    autocomplete: el.getAttribute('autocomplete') || '',
    id: el.id || '',
    name: el.getAttribute('name') || '',
    label: label || labelledBy.join(' '),
    ariaLabel: el.getAttribute('aria-label') || '',
    ariaLabelledBy: label ? labelledBy : [],
    placeholder: el.getAttribute('placeholder') || '',
    type: el.getAttribute('type') || '',
    inputMode: el.getAttribute('inputmode') || '',
    description: [el, ...enclosingGroups(el)]
      .flatMap((node) => [...referencedTexts(node, 'aria-describedby'), node.getAttribute('title') || ''])
      .filter(Boolean)
      .join(' '),
    group: groupTexts(el),
    ...titlesAbove(el),
  };
}

/**
 * A radio group's question lives on its fieldset legend and radiogroup label,
 * not on the individual "Yes"/"No" labels, which are its options.
 */
function describeRadioGroup(radio) {
  const field = describeField(radio);
  const fieldset = radio.closest('fieldset');
  const group = radio.closest('[role=radiogroup]');
  const legend = fieldset ? textOf(fieldset.querySelector('legend')) : '';
  const [question = '', ...alsoAsked] = [legend, ...(group ? ariaNames(group) : [])].filter(Boolean);
  return {
    ...field,
    label: question,
    ariaLabel: '',
    ariaLabelledBy: alsoAsked,
    group: field.group.filter((text) => text !== question && !alsoAsked.includes(text)),
    autocomplete: '',
    type: '',
  };
}

function setNativeValue(el, value) {
  // React overrides the value setter; use the prototype setter so the
  // framework observes the change.
  const proto = Object.getPrototypeOf(el);
  const desc = Object.getOwnPropertyDescriptor(proto, 'value');
  if (desc && desc.set) {
    desc.set.call(el, value);
  } else {
    el.value = value;
  }
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
}

function newResult() {
  return { filled: 0, answered: 0, attached: 0, needsYou: [] };
}

function flagForHuman(el, field, result) {
  el.style.outline = NEEDS_YOU_OUTLINE;
  const label = (field.label || field.ariaLabel || field.name || 'question').trim().slice(0, 120);
  if (!result.needsYou.includes(label)) result.needsYou.push(label);
}

function isVisibleControl(el) {
  for (let node = el; node; node = node.parentElement) {
    if (node.hidden || node.getAttribute('hidden') !== null || node.getAttribute('aria-hidden') === 'true') return false;
    const style = typeof getComputedStyle === 'function' ? getComputedStyle(node) : null;
    if (style && (style.display === 'none' || ['hidden', 'collapse'].includes(style.visibility) || style.opacity === '0')) return false;
  }
  return typeof el.getClientRects !== 'function' || el.getClientRects().length > 0;
}

function fillTextLike(el, result) {
  const field = describeField(el);
  const decision = CareerAgentFieldMapping.classifyField(field, profileRef);
  if (!decision) return;
  // Custom-dropdown widgets (React-select comboboxes, seen on real Greenhouse
  // forms) need a real option chosen, not typed text: never type into them,
  // but do flag a recognised question for the human.
  if (el.getAttribute('role') === 'combobox') {
    if (decision.kind !== 'profile') flagForHuman(el, field, result);
    return;
  }
  if (decision.kind === 'manual') {
    // Essay prompts often mention a name or city; only short fields are flagged.
    if (el.tagName !== 'TEXTAREA') flagForHuman(el, field, result);
    return;
  }
  if (decision.kind === 'profile') {
    if (decision.value && el.tagName !== 'TEXTAREA') {
      setNativeValue(el, decision.value);
      el.style.outline = FILLED_OUTLINE;
      result.filled += 1;
    }
    return;
  }
  const answer = decision.answer;
  if (!answer) {
    flagForHuman(el, field, result);
    return;
  }
  setNativeValue(el, answer.type === 'boolean' ? (answer.value ? 'Yes' : 'No') : answer.value);
  el.style.outline = FILLED_OUTLINE;
  result.answered += 1;
}

function isPlaceholder(option, select, assumeDisabled = false) {
  return CareerAgentFieldMapping.isPlaceholderOption({
    text: option.label || option.textContent || '',
    value: option.value,
    first: option === select.options[0],
    disabled: assumeDisabled || Boolean(option.disabled),
    hidden: Boolean(option.hidden),
    question: option.value === '' ? describeField(select).label : '',
  });
}

function fillSelect(el, result) {
  const field = describeField(el);
  if (!CareerAgentFieldMapping.mapFieldToQuestion(field)) return;
  const answer = CareerAgentFieldMapping.answerFor(field, profileRef);
  // Prompts and disabled options are not answers a person could give.
  const texts = Array.from(el.options || []).map((o) =>
    o.disabled || isPlaceholder(o, el) ? '' : o.label || o.textContent || ''
  );
  let index = -1;
  if (answer) {
    index =
      answer.type === 'boolean'
        ? CareerAgentFieldMapping.matchOptionForBoolean(texts, answer.value)
        : CareerAgentFieldMapping.matchOptionForText(texts, answer.value);
  }
  if (index < 0) {
    flagForHuman(el, field, result);
    return;
  }
  el.selectedIndex = index;
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  el.style.outline = FILLED_OUTLINE;
  result.answered += 1;
}

function fillRadioGroup(radios, result) {
  const field = describeRadioGroup(radios[0]);
  if (!CareerAgentFieldMapping.mapFieldToQuestion(field)) return;
  const answer = CareerAgentFieldMapping.answerFor(field, profileRef);
  const texts = radios.map((r) => (r.labels && r.labels.length ? textOf(r.labels[0]) : r.value));
  let index = -1;
  if (answer) {
    index =
      answer.type === 'boolean'
        ? CareerAgentFieldMapping.matchOptionForBoolean(texts, answer.value)
        : CareerAgentFieldMapping.matchOptionForText(texts, answer.value);
  }
  const anchor = radios[0].closest('fieldset') || radios[0];
  if (index < 0) {
    flagForHuman(anchor, field, result);
    return;
  }
  // Selecting a radio option the way a person does: click() checks it and
  // fires the input/change events React listens for. A radio input has no
  // submit behaviour, so this cannot send the form.
  radios[index].click();
  anchor.style.outline = FILLED_OUTLINE;
  result.answered += 1;
}

/**
 * Attach the resume to the resume upload only (never a cover-letter input).
 * File inputs can't take a path, but a DataTransfer built from bytes can be
 * assigned to `el.files`, which is how a real drop arrives.
 */
function attachResume(resume, result) {
  const decoded = CareerAgentFieldMapping.decodeResume(resume);
  if (!decoded) return;
  document.querySelectorAll('input[type=file]').forEach((el) => {
    if (el.disabled || (el.files && el.files.length)) return; // don't clobber
    if (!CareerAgentFieldMapping.isResumeField(describeField(el))) return;
    try {
      const file = new File([decoded.bytes], decoded.filename, { type: decoded.mime });
      const dt = new DataTransfer();
      dt.items.add(file);
      el.files = dt.files;
      el.dispatchEvent(new Event('change', { bubbles: true }));
      el.style.outline = FILLED_OUTLINE;
      result.attached += 1;
    } catch (err) {
      // The page blocked programmatic assignment: leave it for the human.
    }
  });
}

// The profile for the current pass; set by fillOnce, read by the helpers.
let profileRef = {};

function fillOnce(profile) {
  profileRef = profile || {};
  const result = newResult();

  document
    .querySelectorAll(
      'input[type=text], input[type=email], input[type=tel], input[type=url], input:not([type]), textarea'
    )
    .forEach((el) => {
      if (el.disabled || el.readOnly || el.value || !isVisibleControl(el)) return; // don't clobber
      fillTextLike(el, result);
    });

  document.querySelectorAll('select').forEach((el) => {
    if (el.disabled || !isVisibleControl(el)) return;
    const options = Array.from(el.options || []);
    const selected = el.multiple ? options.filter((o) => o.selected) : [options[el.selectedIndex]];
    // A real first option is still an answer. Fill only an absent selection
    // or an explicit non-answer placeholder, never an existing choice.
    const choice = selected.find((o) => o && !isPlaceholder(o, el));
    if (!choice) {
      fillSelect(el, result);
    } else if (choice.value === '' && isPlaceholder(choice, el, true)) {
      // An empty first option in wording we cannot read ("Bitte wählen"): never
      // overwrite it, but let the person check it.
      const field = describeField(el);
      if (CareerAgentFieldMapping.mapFieldToQuestion(field)) flagForHuman(el, field, result);
    }
  });

  const groups = new Map();
  document.querySelectorAll('input[type=radio]').forEach((el) => {
    const name = el.getAttribute('name');
    if (!name) return;
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(el);
  });
  groups.forEach((radios) => {
    if (radios.some((r) => r.checked)) return; // already answered
    const visible = radios.filter((r) => !r.disabled && isVisibleControl(r));
    if (visible.length) fillRadioGroup(visible, result);
  });

  attachResume(profileRef.resume, result);
  return result;
}

function fillForm(profile) {
  const result = fillOnce(profile);
  // ponytail: some ATS forms (observed live on Greenhouse) still finish a
  // React hydration-mismatch recovery shortly after document_idle, which can
  // silently wipe a field we just filled. One delayed re-pass self-heals
  // that race; it's not a MutationObserver watch, so a slower/second
  // recovery after ~800ms could still win -- upgrade to an observer if that
  // shows up in practice.
  setTimeout(() => fillOnce(profile), 800);
  return result;
}

// Explicitly guarantee we never submit on the user's behalf.
function guardAgainstAutoSubmit() {
  // no-op by design: this script contains no form.submit() or click-submit.
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === 'CAREERAGENT_FILL') {
    guardAgainstAutoSubmit();
    sendResponse(fillForm(msg.profile || {}));
  }
  return true;
});
