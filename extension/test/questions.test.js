'use strict';

/**
 * Screening questions: work authorization, sponsorship, salary, EEO.
 *
 * The critical property: an *unknown* answer yields null -- the question is
 * left for the human -- never a guessed "No" on a real application.
 */

const test = require('node:test');
const assert = require('node:assert');
const {
  mapFieldToQuestion,
  answerFor,
  classifyField,
  matchOptionForBoolean,
  matchOptionForText,
  CONSENT_KEY,
} = require('../src/field_mapping.js');

const PROFILE = {
  email: 'ada@example.com',
  location: 'London, UK',
  answers: {
    work_authorization_country: 'US',
    work_authorized: true,
    requires_sponsorship: false,
    salary_expectation: 'GBP 90,000 per year',
    notice_period: '4 weeks',
    willing_to_relocate: false,
    gender: 'Woman',
  },
};

test('recognises the standard work-authorization phrasings', () => {
  for (const label of [
    'Are you legally authorized to work in the United States?',
    'Are you authorised to work in the UK?',
    'Do you have the right to work in Ireland?',
    'Work Authorization',
  ]) {
    assert.equal(mapFieldToQuestion({ label }).key, 'work_authorized', label);
  }
});

test('sponsorship is distinguished from authorization', () => {
  for (const label of [
    'Will you now or in the future require sponsorship for an employment visa?',
    'Do you need visa sponsorship?',
    'Will you require sponsorship to remain authorized to work?',
  ]) {
    assert.equal(mapFieldToQuestion({ label }).key, 'requires_sponsorship', label);
  }
});

test('maps salary, notice, start date, relocation and EEO questions', () => {
  assert.equal(mapFieldToQuestion({ label: 'Salary Expectations' }).key, 'salary_expectation');
  assert.equal(mapFieldToQuestion({ label: 'Notice period' }).key, 'notice_period');
  assert.equal(mapFieldToQuestion({ label: 'When can you start?' }).key, 'start_date');
  assert.equal(
    mapFieldToQuestion({ label: 'Are you willing to relocate?' }).key,
    'willing_to_relocate'
  );
  assert.equal(mapFieldToQuestion({ label: 'Gender' }).key, 'gender');
  assert.equal(mapFieldToQuestion({ label: 'Veteran Status' }).key, 'veteran_status');
  assert.equal(mapFieldToQuestion({ name: 'disability_status' }).key, 'disability_status');
});

test('identity fields and short-word lookalikes are not questions', () => {
  assert.equal(mapFieldToQuestion({ label: 'First Name' }), null);
  assert.equal(mapFieldToQuestion({ label: 'Search jobs' }), null);
  assert.equal(mapFieldToQuestion({ label: 'Tracing experience' }), null); // "race"
  assert.equal(mapFieldToQuestion(null), null);
});

test('answerFor returns typed answers from the profile', () => {
  assert.deepEqual(answerFor({ label: 'Are you authorized to work in the US?' }, PROFILE), {
    key: 'work_authorized',
    type: 'boolean',
    value: true,
  });
  assert.deepEqual(answerFor({ label: 'Will you require sponsorship in the United States?' }, PROFILE), {
    key: 'requires_sponsorship',
    type: 'boolean',
    value: false,
  });
  assert.equal(answerFor({ label: 'Salary expectation' }, PROFILE).value, 'GBP 90,000 per year');
});

test('an unknown answer is left for the human, not guessed', () => {
  const empty = { email: 'a@b.com', answers: {} };
  assert.equal(answerFor({ label: 'Are you authorized to work in the US?' }, empty), null);
  assert.equal(answerFor({ label: 'Are you authorized to work?' }, { email: 'x' }), null);
  // A wrongly-typed answer is treated as unknown too.
  const wrong = { answers: { work_authorized: 'yes' } };
  assert.equal(answerFor({ label: 'Are you authorized to work?' }, wrong), null);
});

test('demographic answers need the explicit consent marker', () => {
  assert.equal(answerFor({ label: 'Gender' }, PROFILE), null);
  const consented = { answers: { ...PROFILE.answers, [CONSENT_KEY]: true } };
  assert.equal(answerFor({ label: 'Gender' }, consented).value, 'Woman');
});

test('questions win over identity fields; unknowns are classified, not filled', () => {
  const field = { label: 'Are you authorized to work in this location?' };
  const decision = classifyField(field, { location: 'London', answers: {} });
  assert.equal(decision.kind, 'question');
  assert.equal(decision.key, 'work_authorized');
  assert.equal(decision.answer, null);

  assert.deepEqual(classifyField({ label: 'City' }, PROFILE), {
    kind: 'profile',
    key: 'location',
    value: 'London, UK',
  });
  assert.equal(classifyField({ label: 'Favourite colour' }, PROFILE), null);
});

test('boolean option matching picks the right dropdown entry', () => {
  assert.equal(matchOptionForBoolean(['Please select', 'Yes', 'No'], true), 1);
  assert.equal(matchOptionForBoolean(['Please select', 'Yes', 'No'], false), 2);
});

test('boolean matching does not confuse "No" with "Not sure"', () => {
  assert.equal(matchOptionForBoolean(['Not sure', 'No', 'Yes'], false), 1);
});

test('boolean matching reads sentence-style options, negatives first', () => {
  const options = ['I am authorized', 'I am not authorized'];
  assert.equal(matchOptionForBoolean(options, true), 0);
  assert.equal(matchOptionForBoolean(options, false), 1);
  const sponsor = ['Yes, I will require sponsorship', "No, I don't require sponsorship"];
  assert.equal(matchOptionForBoolean(sponsor, true), 0);
  assert.equal(matchOptionForBoolean(sponsor, false), 1);
});

test('no match means -1, so the question is flagged instead', () => {
  assert.equal(matchOptionForBoolean(['Maybe', 'Unclear'], true), -1);
  assert.equal(matchOptionForBoolean([], false), -1);
});

test('text option matching is exact, so "Male" never selects "Female"', () => {
  const options = ['Select...', 'Female', 'Male', 'Decline to self-identify'];
  assert.equal(matchOptionForText(options, 'Male'), 2);
  assert.equal(matchOptionForText(options, 'Woman'), -1);
  assert.equal(matchOptionForText(['She/Her', 'He/Him'], 'she/her'), 0);
  assert.equal(matchOptionForText(options, ''), -1);
});


test('eligibility answers require the explicitly matching country', () => {
  const uk = { answers: { work_authorization_country: 'United Kingdom', work_authorized: true, requires_sponsorship: false, visa_status: 'British citizen' } };
  for (const country of ['UK', 'GB', 'United Kingdom', 'U.K.']) {
    assert.equal(answerFor({ label: `Are you authorized to work in the ${country}?` }, uk).value, true);
    assert.equal(answerFor({ label: `Do you need visa sponsorship in the ${country}?` }, uk).value, false);
  }
  for (const label of [
    'Are you authorized to work in the United States?',
    'Are you authorized to work in Canada?',
    'Are you authorized to work in Atlantis?',
    'Are you authorized to work in this country?',
    'Are you authorized to work?',
    'Will you require sponsorship?',
    'Will you require sponsorship in the US?',
    'Current visa status in India?',
    'Visa status',
  ]) assert.equal(answerFor({ label }, uk), null, label);
  assert.equal(answerFor({ label: 'Current visa status in the UK?' }, uk).value, 'British citizen');
  const noCountry = { answers: { work_authorized: true, requires_sponsorship: false } };
  assert.equal(answerFor({ label: 'Are you authorized to work in the UK?' }, noCountry), null);
  const unknownCountry = { answers: { ...uk.answers, work_authorization_country: 'Atlantis' } };
  assert.equal(answerFor({ label: 'Are you authorized to work in Atlantis?' }, unknownCountry), null);
});

test('negated and compound questions are recognized but left for the human', () => {
  for (const label of [
    'Are you not authorized to work in the United States?',
    'Do you not require sponsorship in the United States?',
    'Are you authorized to work in the United States without visa sponsorship?',
    'Are you authorized to work without visa sponsorship?',
    'Are you authorized to work in the US and do you require sponsorship?',
    'Will you require sponsorship to remain authorized to work in the US?',
    'Are you willing to relocate without assistance?',
  ]) {
    assert.ok(mapFieldToQuestion({ label }), label);
    assert.equal(answerFor({ label }, PROFILE), null, label);
  }
  assert.equal(answerFor({ label: 'Do you not require sponsorship in the US?', name: 'work_authorized' }, PROFILE), null);
});

test('clear expected-pay text prompts preserve the complete supplied amount and units', () => {
  for (const label of [
    'Salary expectations',
    'What are your salary expectations?',
    'Please provide your expected salary',
    'Desired compensation',
    'Expected salary in GBP per year',
    'Expected annual salary GBP',
    'Salary expectation (GBP annually)',
  ]) {
    assert.equal(answerFor({ label }, PROFILE).value, 'GBP 90,000 per year', label);
  }
  for (const [label, salary] of [
    ['Expected hourly rate (USD)', 'USD 42.75 per hour'],
    ['Expected salary EUR per month', 'EUR 4,250.25 per month'],
    ['Expected daily rate INR', 'INR 1,000 per day'],
    ['Expected salary', 'USD 0 per year'],
  ]) {
    assert.equal(answerFor({ label }, { answers: { salary_expectation: salary } }).value, salary, label);
  }
});

test('salary answers abstain on currency and pay-period mismatch instead of converting', () => {
  const hourly = { answers: { salary_expectation: 'USD 42.75 per hour' } };
  for (const label of [
    'Expected salary in EUR per year',
    'Expected salary USD per year',
    'Expected annual salary USD',
    'Expected salary CAD per hour',
    'Expected salary USD per month',
    'Expected salary GBP or USD per hour',
    'Expected salary USD per hour and year',
    'Expected salary USD per week',
    'Expected salary (weekly)',
    'Expected salary in US dollars per hour',
    'Expected salary ($ per hour)',
    'Expected salary (CA$ per hour)',
    'Expected salary (USD $ per hour)',
    'Expected salary in local currency',
  ]) {
    assert.ok(mapFieldToQuestion({ label }), label);
    assert.equal(answerFor({ label }, hourly), null, label);
    assert.equal(classifyField({ label }, hourly).answer, null, label);
  }
});

test('numeric, historical, minimum and inverted salary questions stay for human review', () => {
  for (const field of [
    { label: 'Expected salary', type: 'number' },
    { label: 'Expected salary (numbers only)' },
    { label: 'Expected salary (without currency or units)' },
    { label: 'Expected salary', placeholder: 'e.g. 90000' },
    { label: 'Expected salary', placeholder: '100000' },
    { label: 'Current salary expectations' },
    { label: 'Previous expected salary' },
    { label: 'Last drawn salary', name: 'expected_salary' },
    { label: 'Minimum acceptable salary expectations' },
    { label: 'Do you not have salary expectations?' },
    { label: 'What are your salary expectations and current salary?' },
    { label: 'Expected salary excluding benefits' },
    { label: 'Expected salary net GBP per year' },
    { label: 'Expected salary after tax GBP per year' },
  ]) {
    assert.ok(mapFieldToQuestion(field), JSON.stringify(field));
    assert.equal(answerFor(field, PROFILE), null, JSON.stringify(field));
  }
});

test('ambiguous or malformed salary answer strings cannot fill a real form', () => {
  for (const salary of [
    '90000',
    '$90,000 annually',
    'USD inf per year',
    'USD -1 per year',
    'USD 1,00 per year',
    'USD 4e4 per year',
    'USD 90,000 per week',
    'USD 90,000 per year or EUR 80,000 per year',
  ]) {
    assert.equal(answerFor({ label: 'Salary expectations' }, { answers: { salary_expectation: salary } }), null, salary);
  }
});

test('secondary salary descriptions cannot hide conflicting units or numeric-only constraints', () => {
  const hourly = { answers: { salary_expectation: 'USD 42.75 per hour' } };
  for (const extra of [
    { placeholder: 'EUR per year' },
    { ariaLabel: 'Expected annual salary EUR' },
    { placeholder: '€ per year' },
    { placeholder: 'Numbers only' },
    { placeholder: 'USD per year' },
    { ariaLabel: 'Expected salary USD per hour', placeholder: 'EUR per hour' },
    { inputMode: 'numeric' },
    { inputMode: 'decimal' },
    { description: 'Enter a monthly amount' },
    { description: 'In EUR' },
  ]) {
    const field = { label: 'Expected salary', ...extra };
    assert.equal(answerFor(field, hourly), null, JSON.stringify(field));
  }
  for (const extra of [
    { placeholder: 'USD per hour' },
    { ariaLabel: 'Expected hourly rate USD' },
    { ariaLabel: 'Expected salary USD', placeholder: 'per hour' },
  ]) {
    assert.equal(answerFor({ label: 'Expected salary', ...extra }, hourly).value, 'USD 42.75 per hour');
  }
});

// --- Every visible cue has to agree before a question is answered (#65) ---

const UK = {
  location: 'London',
  answers: {
    work_authorization_country: 'United Kingdom',
    work_authorized: true,
    requires_sponsorship: false,
    willing_to_relocate: true,
    notice_period: '4 weeks',
    start_date: '2027-02-01',
    cover_note: 'I build reliable data systems.',
    gender: 'Woman',
    [CONSENT_KEY]: true,
  },
};

function assertLeftBlank(field) {
  const shown = JSON.stringify(field);
  assert.equal(answerFor(field, UK), null, shown);
  const decision = classifyField(field, UK);
  assert.equal(decision.kind, 'question', shown);
  assert.equal(decision.answer, null, shown);
}

test('label, ARIA, placeholder and surrounding text must agree on country and polarity', () => {
  const label = 'Are you authorized to work in the UK?';
  for (const cue of [
    { ariaLabel: 'Are you authorized to work in the US?' },
    { ariaLabel: 'Are you authorized to work in Atlantis?' },
    { ariaLabel: 'Are you not authorized to work in the UK?' },
    { ariaLabel: 'Do you need visa sponsorship in the UK?' },
    { ariaLabelledBy: ['Are you authorized to work in the UK?', 'United States'] },
    { placeholder: 'United States' },
    { placeholder: 'without sponsorship' },
    { description: 'Answer Yes if you are NOT authorized.' },
    { description: 'This question is for US applicants.' },
    { group: ['United States applicants'] },
    { heading: 'Work authorization: Canada' },
    { autocomplete: 'country-name' },
    { type: 'email' },
  ]) {
    assertLeftBlank({ label, ...cue });
  }
  for (const cue of [
    { ariaLabel: 'Are you authorized to work in the United Kingdom? (required)' },
    { ariaLabel: 'Work authorization' },
    { ariaLabelledBy: [label, 'This field is required'] },
    { placeholder: 'Select an option' },
    { description: 'We ask every UK applicant. Please contact us with questions.' },
    { autocomplete: 'off' },
  ]) {
    assert.equal(answerFor({ label, ...cue }, UK).value, true, JSON.stringify(cue));
  }
  assertLeftBlank({
    label: 'Do you need visa sponsorship in the UK?',
    ariaLabel: 'Can you work in the UK without visa sponsorship?',
  });
  assertLeftBlank({ label: 'Are you willing to relocate?', ariaLabel: 'Are you unwilling to relocate?' });
});

test('a compound or unrelated availability question gets no partial answer', () => {
  for (const label of [
    'What is your notice period and earliest start date?',
    'Notice period / start date',
    'What is your current role and notice period?',
    'Current salary, notice period',
    'Notice period (in days)',
    'Do you have a notice period?',
    'Is your start date flexible?',
    'Are you available to start immediately?',
    'Start date and end date',
    'Start date of your most recent role',
    'Start date of current position',
    'When did you start? (start date)',
    'Dates you are not available to start',
  ]) {
    assertLeftBlank({ label });
  }
  assertLeftBlank({ label: 'Notice period', placeholder: 'and start date' });
  assertLeftBlank({ label: 'Notice period', ariaLabel: 'Start date' });
  assertLeftBlank({ label: 'Start date', heading: 'Employment history' });
  assertLeftBlank({ label: 'Start date', group: ['Education 1'] });
  assertLeftBlank({ label: 'Start date', heading: 'Current employer' });
  assertLeftBlank({ label: 'Start date', name: 'employment[0][start_date]' });
  assertLeftBlank({ label: 'Email', name: 'notice_period' });
  assertLeftBlank({ label: 'Notice period', id: 'notice_period_days' });
});

test('single availability questions are still answered', () => {
  for (const [label, value] of [
    ['Notice period', '4 weeks'],
    ['What is your current notice period? *', '4 weeks'],
    ['How much notice do you need to give your current employer?', '4 weeks'],
    ['Start date', '2027-02-01'],
    ['When can you start?', '2027-02-01'],
    ['If hired, when are you available to start?', '2027-02-01'],
    ['Earliest possible start date (YYYY-MM-DD)', '2027-02-01'],
    ["What's your notice period?", '4 weeks'],
    ['Notice period (if applicable)', '4 weeks'],
    ['If you are currently employed, what is your notice period?', '4 weeks'],
    ['Notice period at current company', '4 weeks'],
    ['When can you start? (approximate date)', '2027-02-01'],
    ['Potential start date', '2027-02-01'],
  ]) {
    assert.equal(answerFor({ label }, UK)?.value, value, label);
  }
  assert.equal(answerFor({ name: 'notice_period' }, UK).value, '4 weeks');
  assert.equal(answerFor({ label: 'Notice period', heading: 'Current employer' }, UK).value, '4 weeks');
  assert.equal(
    answerFor({ label: 'Earliest start date', heading: 'Employment' }, UK).value,
    '2027-02-01'
  );
});

test('the cover note answers only a question about wanting this job', () => {
  for (const label of [
    'Why do you want to leave your current job?',
    'Why are you interested in relocating?',
    'Why do you want to work here and what is your salary expectation?',
    'Why are you interested in us? Why now?',
    'Did you write your own cover letter?',
    'Link to your cover letter',
    'Why do you want to move to Berlin?',
  ]) {
    assertLeftBlank({ label });
  }
  for (const label of ['Why do you want to work here?', 'Cover Letter', 'Why are you interested in our company?']) {
    assert.equal(answerFor({ label }, UK).value, UK.answers.cover_note, label);
  }
});

test('demographic answers are not given for someone else or a second topic', () => {
  assertLeftBlank({ label: 'Emergency contact gender' });
  assertLeftBlank({ label: 'Gender and pronouns' });
  const both = { answers: { ...UK.answers, pronouns: 'she/her' } };
  assert.equal(answerFor({ label: 'Pronouns' }, both).value, 'she/her');
  assert.equal(answerFor({ label: 'Gender and pronouns' }, both), null);
  assertLeftBlank({ label: 'Favourite colour', name: 'gender' });
  assert.equal(answerFor({ label: 'Gender identity', autocomplete: 'sex' }, UK).value, 'Woman');
});

test('two options with the wanted polarity are a different question', () => {
  const options = ['Yes, with sponsorship', 'Yes, without sponsorship', 'No'];
  assert.equal(matchOptionForBoolean(options, true), -1);
  assert.equal(matchOptionForBoolean(options, false), 2);
  assert.equal(matchOptionForBoolean(['Yes', 'No', 'No answer'], false), 1);
  assert.equal(matchOptionForBoolean(['Yes', 'I do not wish to answer'], false), -1);
  assert.equal(matchOptionForBoolean(['I am authorized', 'I am not sure'], false), -1);
});

// --- Placeholder or answer? The text decides, not value="" (#66) ---

const { isPlaceholderOption } = require('../src/field_mapping.js');

test('select prompts are placeholders whatever their value', () => {
  for (const text of [
    '', '   ', '--', '—', '...', '- - -',
    'Select', 'Select...', '-- Select --', 'Please select', 'Please choose', 'Choose an option',
    'Select one', 'Select an answer', 'Select your gender', 'Pick one', 'None selected', 'Yes / No',
  ]) {
    assert.equal(isPlaceholderOption({ text, value: '' }), true, text);
    assert.equal(isPlaceholderOption({ text, value: '0' }), true, text);
  }
});

test('a real choice stays a choice when its value is empty', () => {
  for (const text of [
    'No', 'Yes', 'Prefer not to say', 'None', 'N/A', 'Other', 'Female', '0',
    'Choose not to disclose', 'No answer', 'Bitte wählen',
  ]) {
    assert.equal(isPlaceholderOption({ text, value: '', first: true }), false, text);
  }
  // Not even markup that looks like a placeholder outranks an explicit answer.
  for (const text of ['No', 'Yes', 'Prefer not to say', 'Decline to self-identify']) {
    assert.equal(
      isPlaceholderOption({ text, value: '', first: true, disabled: true, hidden: true }),
      false,
      text
    );
  }
});

test('a foreign-language prompt is recognised by structure only', () => {
  const text = 'Bitte wählen';
  // A disabled option cannot be something the person picked.
  assert.equal(isPlaceholderOption({ text, value: '', first: true, disabled: true }), true);
  assert.equal(isPlaceholderOption({ text, value: '0', first: true, disabled: true, hidden: true }), true);
  assert.equal(isPlaceholderOption({ text, value: '0', first: true, disabled: true }), false);
  assert.equal(isPlaceholderOption({ text, value: '', first: false, disabled: true }), false);
  // ...or because the first option only repeats the label.
  assert.equal(isPlaceholderOption({ text: 'Geschlecht', value: '', first: true, question: 'Geschlecht *' }), true);
});
