'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { mapFieldToProfileKey, fillValueFor } = require('../src/field_mapping.js');

test('autocomplete tokens map to profile keys', () => {
  assert.equal(mapFieldToProfileKey({ autocomplete: 'given-name' }), 'firstName');
  assert.equal(mapFieldToProfileKey({ autocomplete: 'family-name' }), 'lastName');
  assert.equal(mapFieldToProfileKey({ autocomplete: 'email' }), 'email');
  assert.equal(mapFieldToProfileKey({ autocomplete: 'tel' }), 'phone');
});

test('input type is a strong signal', () => {
  assert.equal(mapFieldToProfileKey({ type: 'email' }), 'email');
  assert.equal(mapFieldToProfileKey({ type: 'tel' }), 'phone');
});

test('city or region is never substituted for country of residence', () => {
  const profile = { location: 'London', answers: { work_authorization_country: 'UK' } };
  const country = { autocomplete: 'country-name', label: 'Country', name: 'location' };
  assert.equal(mapFieldToProfileKey(country), null);
  assert.equal(fillValueFor(country, profile), null);
  assert.equal(fillValueFor({ autocomplete: 'address-level2', label: 'City' }, profile), 'London');
});

test('label / aria-label fuzzy matching', () => {
  assert.equal(mapFieldToProfileKey({ label: 'First Name' }), 'firstName');
  assert.equal(mapFieldToProfileKey({ ariaLabel: 'Last name' }), 'lastName');
  assert.equal(mapFieldToProfileKey({ label: 'LinkedIn Profile URL' }), 'linkedin');
  assert.equal(mapFieldToProfileKey({ label: 'GitHub' }), 'github');
});

test('name/id fuzzy matching with varied conventions', () => {
  assert.equal(mapFieldToProfileKey({ name: 'given_name' }), 'firstName');
  assert.equal(mapFieldToProfileKey({ id: 'firstname' }), 'firstName');
  assert.equal(mapFieldToProfileKey({ name: 'candidate_email' }), 'email');
});

test('specific rules beat generic name rule', () => {
  // "First Name" must map to firstName, not fullName (which also matches "name")
  assert.equal(mapFieldToProfileKey({ label: 'First Name' }), 'firstName');
  assert.equal(mapFieldToProfileKey({ label: 'Full Name' }), 'fullName');
});

test('placeholder is the lowest-priority signal', () => {
  assert.equal(mapFieldToProfileKey({ placeholder: 'you@example.com' }), null);
  assert.equal(mapFieldToProfileKey({ placeholder: 'Enter your email' }), 'email');
});

test('unknown fields return null', () => {
  assert.equal(mapFieldToProfileKey({ label: 'Favorite color' }), null);
  assert.equal(mapFieldToProfileKey(null), null);
});

test('a bare "URL" suffix does not steal unrelated service fields', () => {
  // Seen on a real live Lever form: "Twitter URL" was wrongly mapped to
  // "portfolio" because the portfolio rule used to match on "url" alone.
  // There's no profile key for Twitter, so it should now map to nothing.
  assert.equal(mapFieldToProfileKey({ label: 'Twitter URL' }), null);
  // Fields that are actually about the portfolio/website still match.
  assert.equal(mapFieldToProfileKey({ label: 'Portfolio URL' }), 'portfolio');
  assert.equal(mapFieldToProfileKey({ label: 'Personal Website' }), 'portfolio');
});

test('short keywords do not false-positive inside unrelated words', () => {
  // Seen on a real live Greenhouse posting: a custom question labeled
  // "...complete the Constellation application form" was wrongly mapped to
  // "phone" because "tel" is a substring of "Constellation".
  assert.equal(
    mapFieldToProfileKey({ label: 'Please complete the Constellation application form' }),
    null
  );
  // But real phone labels/abbreviations still match, including a trailing
  // colon (a very common label convention this fix must not break).
  assert.equal(mapFieldToProfileKey({ label: 'Tel:' }), 'phone');
  assert.equal(mapFieldToProfileKey({ label: 'Home tel number' }), 'phone');
  assert.equal(mapFieldToProfileKey({ label: 'Telephone' }), 'phone');
});

test('fillValueFor resolves values from the profile', () => {
  const profile = { email: 'a@b.com', firstName: 'Ada', lastName: 'Lovelace' };
  assert.equal(fillValueFor({ autocomplete: 'email' }, profile), 'a@b.com');
  assert.equal(fillValueFor({ label: 'First Name' }, profile), 'Ada');
});

test('fillValueFor composes fullName from parts', () => {
  const profile = { firstName: 'Ada', lastName: 'Lovelace' };
  assert.equal(fillValueFor({ autocomplete: 'name' }, profile), 'Ada Lovelace');
});

test('fillValueFor splits fullName into first/last', () => {
  const profile = { fullName: 'Ada Lovelace' };
  assert.equal(fillValueFor({ label: 'First Name' }, profile), 'Ada');
  assert.equal(fillValueFor({ label: 'Last Name' }, profile), 'Lovelace');
});

test('fillValueFor returns null when nothing matches', () => {
  assert.equal(fillValueFor({ label: 'Favorite color' }, { email: 'a@b.com' }), null);
});

// --- What a field means, not which words it contains (#65) ---

const { classifyField, parseAutocomplete } = require('../src/field_mapping.js');

const CANDIDATE = {
  fullName: 'Ada Lovelace',
  email: 'ada@example.com',
  phone: '+44 20 7946 0958',
  linkedin: 'https://linkedin.com/in/ada',
  github: 'https://github.com/ada',
  portfolio: 'https://ada.example.com',
  location: 'London',
  answers: { work_authorization_country: 'United Kingdom', work_authorized: true },
};

// Blank and handed to the human, never filled.
function assertManual(field) {
  const shown = JSON.stringify(field);
  assert.equal(mapFieldToProfileKey(field), null, shown);
  assert.equal(fillValueFor(field, CANDIDATE), null, shown);
  assert.equal(classifyField(field, CANDIDATE).kind, 'manual', shown);
}

test('the autocomplete token grammar is parsed, not matched as one string', () => {
  for (const [autocomplete, key] of [
    ['section-applicant given-name', 'firstName'],
    ['shipping family-name', 'lastName'],
    ['section-a billing name', 'fullName'],
    ['home tel', 'phone'],
    ['section-a shipping mobile tel-national', 'phone'],
    ['  EMAIL  webauthn ', 'email'],
    ['shipping address-level2', 'location'],
  ]) {
    assert.equal(mapFieldToProfileKey({ autocomplete }), key, autocomplete);
  }
});

test('off, on and vendor strings say nothing about meaning, so the label decides', () => {
  for (const autocomplete of ['', 'off', 'on', 'nope', 'custom-question-17', 'section-a', 'webauthn']) {
    assert.equal(parseAutocomplete(autocomplete), null, autocomplete);
    assert.equal(mapFieldToProfileKey({ autocomplete, label: 'First Name' }), 'firstName', autocomplete);
    assert.equal(classifyField({ autocomplete, label: 'Favourite colour' }, CANDIDATE), null);
  }
});

test('an unsupported or malformed autocomplete field name abstains despite a friendly label', () => {
  for (const autocomplete of [
    'country-name',
    'section-home country-name',
    'shipping country',
    'section-a billing street-address',
    'address-line1',
    'address-level1',
    'postal-code',
    'additional-name',
    'section-a additional-name',
    'nickname',
    'username',
    'organization',
    'tel-country-code',
    'home tel-extension',
    'fax tel',
    'pager tel',
    'work email',
    'cc-name',
    'given-name family-name',
    'email off',
    'home given-name',
  ]) {
    for (const label of ['', 'Name', 'Location', 'Phone', 'Email']) {
      assertManual({ autocomplete, label, name: 'location' });
    }
  }
});

test('autocomplete that contradicts the visible label is left for the human', () => {
  for (const field of [
    { autocomplete: 'name', label: 'First name' },
    { autocomplete: 'given-name', label: 'Last name' },
    { autocomplete: 'email', label: 'Phone' },
    { autocomplete: 'name', label: 'Middle name' },
    { autocomplete: 'name', label: 'Reference name' },
    { autocomplete: 'name', label: 'Name', ariaLabel: 'Current employer' },
    { autocomplete: 'section-referee name', label: 'Name' },
    { autocomplete: 'name', label: 'Name of your most recent boss' },
    { autocomplete: 'address-level2', label: 'State' },
    { autocomplete: 'url', label: 'Twitter URL' },
  ]) {
    assertManual(field);
  }
  // `url` is generic: the label may say which of the candidate's links it is.
  assert.equal(mapFieldToProfileKey({ autocomplete: 'url', label: 'LinkedIn URL' }), 'linkedin');
  assert.equal(mapFieldToProfileKey({ autocomplete: 'url', label: 'Website' }), 'portfolio');
  assert.equal(mapFieldToProfileKey({ autocomplete: 'url' }), 'portfolio');
  // A precise token vouches for a label the English rules cannot read.
  assert.equal(mapFieldToProfileKey({ autocomplete: 'given-name', label: 'Prénom' }), 'firstName');
  assert.equal(
    mapFieldToProfileKey({ autocomplete: 'tel', label: 'Phone (we only call to arrange interviews)' }),
    'phone'
  );
});

test("another person's, employer's or partial name is never the candidate's", () => {
  for (const label of [
    'Middle name',
    'Middle initial of your name',
    'Maiden name',
    'Preferred name',
    'Employer name',
    "Current employer's name",
    'Company name',
    'School name',
    'Reference name',
    'Referee 1 full name',
    'Emergency contact name',
    'Name of the person who referred you',
    'Signature (type your full name)',
    'Reference email',
    "Supervisor's phone",
    'Emergency contact phone',
    'Work email',
    'Name and email',
    'Email or phone',
    'How did you hear about us? (LinkedIn, GitHub, other)',
    'GitHub username',
    'Is this your legal name?',
  ]) {
    assertManual({ label });
    assertManual({ ariaLabel: label });
    assertManual({ placeholder: label });
  }
  assertManual({ type: 'email', label: 'Referee' });
  assertManual({ type: 'tel', label: 'Fax' });
  assertManual({ label: 'Name', name: 'referenceName' });
  assertManual({ label: 'Name', id: 'emergency_contact_name' });
  assertManual({ label: 'Email', description: "Enter your referee's email, not your own" });
  assertManual({ label: 'Name', description: 'Someone we can call in an emergency' });
  assertManual({ label: '推薦人', name: 'name' }); // unreadable is not the same as unlabelled
});

test('a section about someone else covers the plain fields inside it', () => {
  for (const context of [
    { group: ['Reference 1'] },
    { group: ['Personal details', 'Emergency contact'] },
    { heading: 'Professional references' },
    { heading: 'Current employer' },
    { heading: 'Education' },
    { heading: 'Apply', titles: ['Reference #2'] },
    { titles: ['Referee name'] },
  ]) {
    assertManual({ label: 'Name', ...context });
    assertManual({ label: 'Email', type: 'email', ...context });
    assertManual({ label: 'Location', ...context });
  }
  // A job title or an ordinary section heading is not a section about a person.
  for (const heading of ['Reference Data Engineer', 'Reference: 48213', 'Recruiter', 'Personal information', 'Apply for this job']) {
    assert.equal(mapFieldToProfileKey({ label: 'Name', heading }), 'fullName', heading);
  }
  assert.equal(mapFieldToProfileKey({ label: 'GitHub URL', heading: 'Experience' }), 'github');
});

test('a city or region never fills a street, state, country or compound address field', () => {
  for (const field of [
    { label: 'Street address' },
    { label: 'Address' },
    { label: 'Address line 1', name: 'location' },
    { label: 'State', name: 'location_state' },
    { label: 'Country', name: 'location' },
    { label: 'Country of residence', id: 'location' },
    { label: 'City, State, ZIP' },
    { label: 'Location', placeholder: 'Country' },
    { label: 'City of birth' },
    { label: 'Preferred office location' },
  ]) {
    assertManual(field);
  }
  // Residence is never inferred from the work-authorization country either.
  assert.equal(fillValueFor({ label: 'Country of residence' }, CANDIDATE), null);
});

test('the ordinary identity labels on supported forms still fill', () => {
  for (const [field, key] of [
    [{ label: 'First Name*', id: 'first_name', autocomplete: 'given-name' }, 'firstName'],
    [{ label: 'Last Name *', name: 'job_application[last_name]' }, 'lastName'],
    [{ label: 'Full name✱', name: 'name' }, 'fullName'],
    [{ label: 'Full legal name (required)' }, 'fullName'],
    [{ label: 'First and last name' }, 'fullName'],
    [{ label: 'What is your name?' }, 'fullName'],
    [{ label: 'Name', id: '_systemfield_name', placeholder: 'Type here...' }, 'fullName'],
    [{ label: 'Family name / Surname', name: 'name[last]' }, 'lastName'],
    [{ label: 'Email address', type: 'email', placeholder: 'name@company.com' }, 'email'],
    [{ label: 'E-mail', ariaLabel: 'E-mail (required)' }, 'email'],
    [{ label: 'Please confirm your email' }, 'email'],
    [{ label: 'Phone number (with country code)', type: 'tel', placeholder: '+1 555 0100' }, 'phone'],
    [{ label: 'Mobile phone' }, 'phone'],
    [{ label: 'LinkedIn URL', name: 'urls[LinkedIn]', placeholder: 'https://linkedin.com/in/your-name' }, 'linkedin'],
    [{ label: 'Link to your GitHub profile' }, 'github'],
    [{ label: 'Portfolio website, if applicable' }, 'portfolio'],
    [{ label: 'Location (City)*', id: 'job_application_location' }, 'location'],
    [{ label: 'Current location', name: 'location' }, 'location'],
    [{ label: 'City', name: 'address[city]' }, 'location'],
  ]) {
    assert.equal(mapFieldToProfileKey(field), key, JSON.stringify(field));
    assert.equal(classifyField(field, CANDIDATE).kind, 'profile');
  }
});

test('harmless wording around an ordinary label does not cost the candidate the field', () => {
  for (const [key, labels] of Object.entries({
    firstName: ['First Name (as shown on ID)', 'Legal first name as it appears on your passport'],
    lastName: ['Last Name (as shown on ID)'],
    fullName: [
      'Full name (as it appears on your resume)',
      'Full legal name as it appears on your LinkedIn',
      'Legal Name (First & Last)',
      'First name and last name',
      'Full name (first, last)',
    ],
    email: ['Email ID', 'E-Mail-Adresse', 'What is the best email to reach you at?', 'Current email address', 'Preferred email', 'Email address (we will use this to contact you)'],
    phone: ['Current phone number', 'Mobile phone (incl. country code)', 'Phone number with area code'],
    linkedin: [
      'LinkedIn account',
      'LinkedIn (full URL)',
      'Please include your LinkedIn profile',
      'LinkedIn Profile URL (please include https://)',
    ],
    github: ['GitHub account', 'GitHub link (if you have one)'],
    location: [
      'What city are you currently based in?',
      'Which city do you currently live in?',
      'City you reside in',
      'Home city',
    ],
  })) {
    for (const label of labels) assert.equal(mapFieldToProfileKey({ label }), key, label);
  }
});

test('an aside or qualifier never hides whose, or which, value is wanted', () => {
  for (const label of [
    'Name as it appears on your reference letter',
    'First name (your manager)',
    'Email (and phone)',
    'Email (work)',
    'Phone (backup)',
    'LinkedIn (company page)',
    'Signature (email)',
    'How did you hear about us? (LinkedIn)',
    'Location (where you want to work)',
    'Website (where you found this job)',
    'Name (in Chinese characters)',
    'City you want to live in',
    'Phone type',
    'Country code',
    'City, State',
    'What city and state do you live in?',
  ]) {
    assertManual({ label });
  }
});

test('a control whose type and name both say email needs no readable label', () => {
  for (const name of ['email', '_systemfield_email']) {
    assert.equal(mapFieldToProfileKey({ type: 'email', name, label: 'Correo electrónico' }), 'email', name);
  }
  assert.equal(mapFieldToProfileKey({ type: 'tel', name: 'phone', label: 'Telefonnummer' }), 'phone');
  // One of the two is not enough, and neither outranks a cue we can read.
  assertManual({ type: 'email', label: 'Correo electrónico' });
  assertManual({ name: 'email', label: 'Correo electrónico' });
  assertManual({ type: 'email', name: 'reference_email', label: 'Correo electrónico' });
  assertManual({ type: 'email', name: 'email', label: 'Referee' });
  assertManual({ type: 'email', name: 'email', label: 'Email of your last boss' });
  assertManual({ type: 'email', name: 'phone', label: 'Kontakt' });
});

test('each autocomplete rule holds on its own, without a second conflicting cue', () => {
  for (const autocomplete of [
    'country', 'address-line2', 'postal-code', 'cc-name', 'bday', 'tel-extension', 'honorific-prefix',
    'work email', 'work tel', 'fax tel', 'home given-name', 'given-name family-name',
  ]) {
    assertManual({ autocomplete });
  }
  assert.equal(mapFieldToProfileKey({ autocomplete: 'address-level2', label: 'City' }), 'location');
});

test('an example address says which service is meant, and nothing else', () => {
  const linkedin = 'https://www.linkedin.com/in/your-name';
  assert.equal(mapFieldToProfileKey({ label: 'Profile URL', placeholder: linkedin }), 'linkedin');
  assert.equal(mapFieldToProfileKey({ label: 'Website', placeholder: 'https://www.your-name.com' }), 'portfolio');
  assertManual({ label: 'Website', placeholder: linkedin });
});

test('a name part or an unlabelled id is not mistaken for the whole name', () => {
  assertManual({ label: 'Name', name: 'name[first]' });
  assertManual({ label: 'Name', placeholder: 'Last' });
  assertManual({ name: 'event_name' });
  assert.equal(mapFieldToProfileKey({ name: 'applicant_name' }), 'fullName');
  assert.equal(mapFieldToProfileKey({ type: 'email', name: 'emailAddress' }), 'email');
  assert.equal(mapFieldToProfileKey({ label: 'First (Given) Name' }), 'firstName');
  assert.equal(mapFieldToProfileKey({ label: 'Last (Family) Name' }), 'lastName');
});

test('a group about someone else counts even when its wording is not a plain title', () => {
  assertManual({ label: 'Name', group: ['Details of your current supervisor'] });
  assertManual({ label: 'Phone', group: ['Someone to call in an emergency'] });
  assert.equal(mapFieldToProfileKey({ label: 'Phone', group: ['Phone'] }), 'phone');
});

test('an id that names something else overrules a generic label', () => {
  for (const [label, names] of [
    ['Name', ['project_name', 'witnessName', 'name_of_institution', 'teams[0][name]']],
    ['Email', ['recruiter_email', 'referenceEmail', 'email_work']],
    ['Phone', ['colleague_phone', 'emergencyPhone']],
    ['Location', ['job_location', 'interview-location']],
  ]) {
    for (const name of names) {
      assertManual({ label, name });
      assertManual({ label, id: name });
    }
  }
  // Ids used by the supported forms, and ones that say nothing.
  for (const [label, name, key] of [
    ['Name', '_systemfield_name', 'fullName'],
    ['First Name', 'job_application[first_name]', 'firstName'],
    ['Email', 'applicantEmail', 'email'],
    ['Phone', 'phone_number', 'phone'],
    ['Phone Number', 'q-phone', 'phone'],
    ['Email', 'apply_form_main_email', 'email'],
    ['Name', 'q_name', 'fullName'],
    ['Current location', 'location-input', 'location'],
    ['Location (City)', 'candidate-location', 'location'],
    ['LinkedIn URL', 'urls[LinkedIn]', 'linkedin'],
    ['Name', 'question_8842[text]', 'fullName'],
  ]) {
    assert.equal(mapFieldToProfileKey({ label, name }), key, name);
  }
});
