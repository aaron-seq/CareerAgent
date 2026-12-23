/**
 * Field mapping: given a form field's signals, decide which profile key fills
 * it. This is the testable heart of the autofill extension -- pure functions,
 * no DOM, no chrome APIs, so it runs under `node --test`.
 *
 * Evidence comes from the HTML `autocomplete` tokens, the input type, the
 * <label>/ARIA/placeholder text a person sees, and the name/id. Matching a
 * keyword only *recognises* a field. It is filled when every cue agrees on one
 * meaning about the candidate; contradictory, compound or unrelated fields are
 * reported as `manual` for the human, because a wrong answer on an application
 * is worse than a blank.
 *
 * The extension NEVER submits a form; it only fills. A human reviews and
 * clicks submit.
 */

'use strict';

// Canonical profile keys we know how to fill.
const PROFILE_KEYS = [
  'firstName',
  'lastName',
  'fullName',
  'email',
  'phone',
  'linkedin',
  'github',
  'portfolio',
  'location',
];

// autocomplete field name -> profile key.
const AUTOCOMPLETE_MAP = {
  'given-name': 'firstName',
  'family-name': 'lastName',
  name: 'fullName',
  email: 'email',
  tel: 'phone',
  'tel-national': 'phone',
  url: 'portfolio',
  'address-level2': 'location',
};

// The other field names in the HTML standard. The page has said exactly what it
// wants and we do not hold it, so a similar-looking label must not overrule it.
// In particular, location is the candidate's city/region, never a country.
const UNSUPPORTED_AUTOCOMPLETE = new Set(
  `honorific-prefix additional-name honorific-suffix nickname username new-password
  current-password one-time-code organization-title organization street-address
  address-line1 address-line2 address-line3 address-level4 address-level3 address-level1
  country country-name postal-code cc-name cc-given-name cc-additional-name cc-family-name
  cc-number cc-exp cc-exp-month cc-exp-year cc-csc cc-type transaction-currency
  transaction-amount language bday bday-day bday-month bday-year sex photo tel-country-code
  tel-area-code tel-local tel-local-prefix tel-local-suffix tel-extension impp`.split(/\s+/)
);
const CONTACT_MODIFIERS = ['home', 'work', 'mobile', 'fax', 'pager'];

// Ordered keyword rules. A matched phrase is consumed, so more specific rules
// (first/last name) precede generic ones (name). `filler` lists words that may
// surround the keyword without changing whose, or which, value is asked for.
const KEYWORD_RULES = [
  {
    key: 'fullName',
    any: ['first and last name', 'first name and last name', 'first and last', 'first last'],
  },
  {
    key: 'firstName',
    any: ['first given name', 'first name', 'firstname', 'given name', 'givenname', 'fname'],
    filler: 'legal',
  },
  {
    key: 'lastName',
    any: ['last family name', 'last name', 'lastname', 'family name', 'surname', 'lname'],
    filler: 'legal',
  },
  {
    key: 'email',
    any: ['email address', 'e-mail address', 'email', 'e-mail'],
    filler: 'personal contact current preferred primary best reach at confirm verify re id adresse',
  },
  {
    key: 'phone',
    any: ['phone', 'mobile', 'telephone', 'tel'],
    filler: 'personal contact current preferred primary best reach home cell number',
  },
  { key: 'linkedin', any: ['linkedin'], filler: 'profile url link page public account' },
  { key: 'github', any: ['github'], filler: 'profile url link page public account' },
  // Deliberately no bare "url" here: real ATS forms have several "<service>
  // URL" fields (LinkedIn URL, GitHub URL, Twitter URL, Portfolio URL...);
  // matching on "url" alone stole unrelated ones (e.g. "Twitter URL", seen
  // on a real live Lever form) since it's checked before any service-less
  // fallback. "portfolio"/"website" are specific enough signals on their own.
  {
    key: 'portfolio',
    any: ['portfolio', 'website', 'personal site'],
    filler: 'personal url link page site online',
  },
  {
    key: 'location',
    any: ['location', 'city'],
    filler: 'where which are do in located based current currently live reside residence home town',
  },
  // Recognised so the field is handed over, but there is no saved value: a city
  // or region is not a street, state, postcode or country.
  {
    key: 'addressPart',
    any: ['street', 'state', 'province', 'county', 'country', 'zip', 'postcode', 'postal', 'region'],
  },
  { key: 'address', any: ['address'] },
  { key: 'fullName', any: ['full name', 'fullname', 'your name', 'name'], filler: 'legal' },
];

// Words that surround any prompt without changing its meaning.
const FILLER = new Set(
  `a an the your my our you please enter type provide include paste add share insert input select
  choose pick full have give us tell what whats is s of for to this here field question answer option one below click
  tap required optional mandatory if applicable any and or e g eg example valid yes no
  candidate candidates applicant applicants`.split(/\s+/)
);

// Wording that never changes which value is wanted: a question number, the verb in
// "please state your name", a dialling code, and "as it appears on your passport".
const QUALIFIER =
  /^\d+ |\bplease state\b|\b(?:with|incl(?:ud(?:e|ing))?) (?:country|area) code\b| as (?:it )?(?:appears|shown) on .*/g;

// Someone or something other than the candidate, or a part or variant of a name
// or number that the profile does not hold.
const NOT_THE_CANDIDATE = [
  'reference', 'references', 'referee', 'referees', 'referral', 'referrals', 'referrer',
  'referred', 'recommender', 'emergency', 'next of kin', 'spouse', 'partner', 'husband', 'wife',
  'parent', 'father', 'mother', 'child', 'children', 'brother', 'sister', 'sibling', 'guardian',
  'friend', 'relative', 'witness', 'cardholder', 'landlord', 'colleague',
  'coworker', 'supervisor', 'manager', 'recruiter', 'employer', 'employers', 'company',
  'organization', 'organisation', 'agency', 'school', 'university', 'college', 'institution',
  'department', 'team', 'project', 'secondary', 'alternate', 'alternative',
  'middle', 'maiden', 'former', 'previous', 'nickname', 'alias', 'initial', 'initials',
  'preferred name', 'preferred first name', 'preferred last name', 'preferred full name',
  'suffix', 'prefix', 'username', 'user name', 'display name', 'fax', 'pager', 'extension', 'ext',
  'phone type', 'work phone', 'work email', 'work e mail', 'work mobile', 'work number', 'phone work',
  'email work', 'business phone', 'business email', 'office',
];

// Section titles are matched whole, so a job title such as "Reference Data
// Engineer" or a job "Reference: 48213" above the form is not a section.
const SECTION_NOUN =
  '(?: (?:details|information|info|contact|contacts|history|section|and|education|experience|name|\\d{1,2}))*$';
const SECTION_LEAD =
  '^(?:(?:your|professional|personal|character|academic|current|previous|most|recent|last|past|former) )*';
const OTHER_PERSON_SECTION = new RegExp(
  `${SECTION_LEAD}(?:employer )?(?:references?|referees?|emergency contacts?|next of kin|employers?|company)${SECTION_NOUN}`
);
const HISTORY_SECTION = new RegExp(
  `${SECTION_LEAD}(?:employment|(?:work|job|career) (?:history|experience)|experience|education|school|university)${SECTION_NOUN}`
);
const OTHER_PERSON = /\b(?:references?|referees?|emergency|next of kin|spouse|supervisor|employer)\b/;
// In help text only a direct "referee's email" counts; "your manager will
// email you" says nothing about whose address the field wants.
const OTHER_PERSON_VALUE =
  /\b(?:emergency|referees?|next of kin|spouse)\b|\b(?:references?|supervisor|manager|employer|company|school)(?: s)? (?:full |first |last )?(?:name|email|e mail|phone|mobile|telephone|city|location|address)\b/;

// A yes/no question is not a request for the value it mentions.
const YES_NO_LEAD = /^(?:are|is|am|can|could|do|does|did|will|would|have|has|had|may|should) /;

function normalize(text) {
  // Strip diacritics so "Résumé" matches "resume", and invisible characters so
  // they can't split a word.
  return (text || '')
    .toString()
    .normalize('NFD')
    .replace(/[\u0300-\u036f\u00ad\u200b-\u200d\u2060\ufeff]/g, '')
    .trim()
    .toLowerCase();
}

// For fuzzy matching, treat any run of non-alphanumeric characters (_ - : .
// * etc.) as a space, so "given_name", "given-name", and "Phone:" all match
// on plain words ("given name", "phone"). Letters of every script are kept: a
// label we cannot read must not look like a missing label.
function normalizeForFuzzy(text) {
  return normalize(text).replace(/[^\p{L}\p{M}\p{N}]+/gu, ' ').trim();
}

// Word/phrase-boundary substring check. Plain `.includes()` false-positives
// on short keywords hiding inside unrelated words -- e.g. rule keyword "tel"
// (for phone) matching inside a label like "...complete the Constellation
// application form" (seen on a real live Greenhouse posting). Both sides are
// pre-normalized to single-space-separated words, so padding with spaces and
// checking for " phrase " gives a cheap exact word/phrase match.
function includesWord(haystack, phrase) {
  return phrase !== '' && (' ' + haystack + ' ').includes(' ' + phrase + ' ');
}

function isFiller(text) {
  return text.split(' ').every((word) => FILLER.has(word) || /^\d*$/.test(word));
}

/**
 * Parse an `autocomplete` value with the HTML standard's grammar:
 * [section-*] [shipping|billing] [home|work|mobile|fax|pager] field [webauthn].
 *
 * @returns {{field: string|null, key: string|null}|null} null when the value
 *   says nothing about meaning ("off", "on", vendor strings); `key: null` when
 *   it names something we must not fill, or contradicts itself.
 */
function parseAutocomplete(value) {
  const tokens = normalize(value).split(/\s+/).filter(Boolean);
  const isField = (t) =>
    Object.prototype.hasOwnProperty.call(AUTOCOMPLETE_MAP, t) || UNSUPPORTED_AUTOCOMPLETE.has(t);
  if (!tokens.some(isField)) return null;
  if (tokens[tokens.length - 1] === 'webauthn') tokens.pop();
  const field = tokens.pop();
  if (tokens.length && tokens[0].startsWith('section-')) tokens.shift();
  if (['shipping', 'billing'].includes(tokens[0])) tokens.shift();
  const modifier = CONTACT_MODIFIERS.includes(tokens[0]) ? tokens.shift() : null;
  if (tokens.length || !isField(field)) return { field: null, key: null };
  // The profile holds the candidate's own email and phone, not a work or fax line.
  if (modifier && (!/^(?:tel|email|impp)/.test(field) || !['home', 'mobile'].includes(modifier))) {
    return { field, key: null };
  }
  return { field, key: AUTOCOMPLETE_MAP[field] || null };
}

/** Example addresses are not prose; keep only which known service they show. */
function withoutExampleAddresses(text) {
  return (text || '')
    .toString()
    .replace(/\S+@\S+/g, ' ')
    .replace(/(?:https?:\/\/|www\.)\S+|\b[\w.-]+\.(?:com|org|net|io|dev|me)\b\S*/gi, (url) => {
      const service = /linkedin|github/i.exec(url);
      return service ? ` ${service[0]} ` : ' ';
    });
}

/** The profile keys a cue mentions, and the words no rule accounts for. */
function readIdentityCue(text) {
  let rest = ` ${normalizeForFuzzy(text).replace(QUALIFIER, ' ').trim()} `;
  const keys = new Set();
  for (const rule of KEYWORD_RULES) {
    for (const phrase of rule.any.map(normalizeForFuzzy)) {
      while (rest.includes(` ${phrase} `)) {
        keys.add(rule.key);
        rest = rest.replace(` ${phrase} `, ' | '); // keep the gap: no new phrases
      }
    }
  }
  return { keys, words: rest.split(' ').filter((w) => w && w !== '|') };
}

function mentionsSomeoneElse(text) {
  // Also split camelCase, for ids such as "referenceName".
  const spaced = (text || '').toString().replace(/([a-z0-9])([A-Z])/g, '$1 $2');
  return [text, spaced].map(normalizeForFuzzy).some((t) => NOT_THE_CANDIDATE.some((w) => includesWord(t, w)));
}

/** Text of the enclosing groups and of the titles above the field, normalized. */
function sectionsOf(field) {
  return [...(field.group || []), field.heading, ...(field.titles || [])]
    .map(normalizeForFuzzy)
    .filter(Boolean);
}

function inSectionAboutSomeoneElse(field) {
  return (
    sectionsOf(field).some((t) => OTHER_PERSON_SECTION.test(t)) ||
    (field.group || []).some((t) => OTHER_PERSON.test(normalizeForFuzzy(t)))
  );
}

function inHistorySection(field) {
  return sectionsOf(field).some((t) => HISTORY_SECTION.test(t));
}

/**
 * Which profile value a field asks for.
 * @returns {{recognized: boolean, key: string|null}} `recognized` without a key
 *   means identity-like but contradictory, compound or about something else.
 */
function resolveIdentity(field) {
  const manual = { recognized: true, key: null };
  const declared = parseAutocomplete(field.autocomplete);
  if (declared && !declared.key) return manual;

  const labels = [field.label, field.ariaLabel, ...(field.ariaLabelledBy || [])]
    .map(withoutExampleAddresses)
    .filter((t) => normalizeForFuzzy(t));
  const placeholder = withoutExampleAddresses(field.placeholder);
  const visible = [...labels, placeholder].map(readIdentityCue);
  const coded = [field.name, field.id].map(readIdentityCue);

  const keys = new Set(visible.flatMap((cue) => [...cue.keys]));
  // `url` is any link of the candidate's; the label may say which one.
  const precise = declared && declared.field !== 'url' ? declared.key : null;
  if (precise) keys.add(precise);
  // input type=email/tel say what kind of value it is, not whose.
  const typed = { email: 'email', tel: 'phone' }[normalize(field.type)];
  if (typed) keys.add(typed);
  // "name" and "address" are generic in ids (address[city], contact_name_email).
  const known = keys.size > 0;
  for (const cue of coded) {
    for (const key of cue.keys) {
      if (!known || !['fullName', 'address'].includes(key)) keys.add(key);
    }
  }
  if (keys.has('location') && !visible.some((cue) => cue.keys.has('address'))) keys.delete('address');
  if (declared && !precise && !keys.size) keys.add('portfolio');

  const [key] = keys;
  // An id that merely contains "state" or "country" is not worth flagging.
  const seen = visible.some((cue) => cue.keys.size);
  if (!keys.size || (!seen && ![...keys].some((k) => PROFILE_KEYS.includes(k)))) {
    return { recognized: false, key: null };
  }
  if (keys.size > 1 || !PROFILE_KEYS.includes(key)) return manual;

  const about = [...labels, placeholder, field.name, field.id, field.autocomplete];
  if (about.some(mentionsSomeoneElse)) return manual;
  if (OTHER_PERSON_VALUE.test(normalizeForFuzzy(field.description))) return manual;
  const isLink = ['linkedin', 'github', 'portfolio'].includes(key);
  if (inSectionAboutSomeoneElse(field) || (!isLink && inHistorySection(field))) return manual;
  // name[first] under a shared "Name" label
  const namePart = (w) => ['first', 'last', 'given', 'family'].includes(w);
  if (key === 'fullName' && [...visible, ...coded].some((cue) => cue.words.some(namePart))) return manual;
  const allowed = new Set(
    KEYWORD_RULES.filter((r) => r.key === key).flatMap((r) => (r.filler || '').split(' '))
  );
  const understood = (w) => FILLER.has(w) || allowed.has(w);
  // Ids get the same scrutiny, apart from generated parts and form prefixes.
  const codeWord = (w) => understood(w) || /\d/.test(w) || ['job', 'application', 'systemfield', 'form', 'user'].includes(w);
  const plainId = (cue) => cue.keys.has(key) && cue.words.every(codeWord);
  if (precise || (typed && coded.some(plainId))) {
    // The token, or an input type with a matching name, vouches for a label we
    // cannot read ("Prénom") and for help text after it, but not for a
    // readable "Name of your last boss".
    for (const text of labels) {
      const clause = text.split(/[(.,:;\n\u2013\u2014]| - /).map(readIdentityCue).find((cue) => cue.keys.has(key));
      if (clause && !clause.words.every(understood)) return manual;
    }
    return { recognized: true, key };
  }
  // Otherwise the wording itself must be fully understood. Only the keywords that
  // have a single meaning may be followed by an aside, "(we only email you once)".
  const asides = ['email', 'phone', 'linkedin', 'github'].includes(key) ? /\([^)]*\)/g : /$^/;
  for (const text of labels.length ? labels : [placeholder]) {
    if (!readIdentityCue(text.replace(asides, ' ')).words.every(understood)) return manual;
    if (YES_NO_LEAD.test(normalizeForFuzzy(text))) return manual; // "Is this your email?"
  }
  // "project_name" with no visible keyword
  if (['fullName', 'location'].includes(key) && !seen && !coded.every((cue) => cue.words.every(codeWord))) return manual;
  return { recognized: true, key };
}

/**
 * @param {object} field - {autocomplete, id, name, label, ariaLabel, ariaLabelledBy,
 *   placeholder, type, description, group, heading, titles}; every property is optional
 * @returns {string|null} a profile key, or null if unknown or left to the human
 */
function mapFieldToProfileKey(field) {
  return field ? resolveIdentity(field).key : null;
}

/**
 * Resolve the string value to type into a field for a given profile.
 * Falls back to composing fullName from first/last (and vice versa).
 */
function fillValueFor(field, profile) {
  const key = mapFieldToProfileKey(field);
  if (!key || !profile) return null;

  if (profile[key] != null && profile[key] !== '') return profile[key];

  if (key === 'fullName' && (profile.firstName || profile.lastName)) {
    return [profile.firstName, profile.lastName].filter(Boolean).join(' ');
  }
  if (key === 'firstName' && profile.fullName) {
    return profile.fullName.split(/\s+/)[0];
  }
  if (key === 'lastName' && profile.fullName) {
    const parts = profile.fullName.split(/\s+/);
    return parts.length > 1 ? parts[parts.length - 1] : null;
  }
  return null;
}

// ---------------------------------------------------------------------------
// Screening questions (work authorization, sponsorship, salary, start date...)
//
// These usually arrive as a <select> or a yes/no radio group, and they are
// what stalls an autofill run. Answers come from `profile.answers`, which the
// app builds from the candidate's own CandidateProfile (core/apply.py
// build_answers). The keys below are that contract; tests/test_apply.py
// checks every Python key appears here.
//
// Rule: an absent answer is UNKNOWN. The question is left blank and flagged
// for the human -- never answered with a guessed "No".
// ---------------------------------------------------------------------------

const BOOLEAN_ANSWER_KEYS = ['work_authorized', 'requires_sponsorship', 'willing_to_relocate'];
const TEXT_ANSWER_KEYS = [
  'visa_status',
  'salary_expectation',
  'notice_period',
  'start_date',
  'cover_note',
];
// EEO answers: used only when the export carries the consent marker.
const DEMOGRAPHIC_ANSWER_KEYS = [
  'pronouns',
  'gender',
  'ethnicity',
  'veteran_status',
  'disability_status',
];
const CONSENT_KEY = 'share_demographics';
const AUTHORIZATION_COUNTRY_KEY = 'work_authorization_country';

// Ordered: sponsorship is checked before authorization because sponsorship
// questions often also say "authorized", never the reverse.
const QUESTION_RULES = [
  {
    key: 'requires_sponsorship',
    type: 'boolean',
    any: [
      'require sponsorship',
      'need sponsorship',
      'visa sponsorship',
      'immigration sponsorship',
      'sponsorship for an employment visa',
      'sponsorship now or in the future',
      'require immigration',
    ],
  },
  {
    key: 'work_authorized',
    type: 'boolean',
    any: [
      'authorized to work',
      'authorised to work',
      'eligible to work',
      'right to work',
      'work authorization',
      'work authorisation',
    ],
  },
  {
    key: 'willing_to_relocate',
    type: 'boolean',
    any: ['willing to relocate', 'open to relocation', 'able to relocate', 'open to relocating'],
  },
  {
    key: 'salary_expectation',
    type: 'text',
    any: [
      'salary expectation',
      'salary expectations',
      'expected salary',
      'expected annual salary',
      'expected monthly salary',
      'expected hourly salary',
      'expected hourly rate',
      'expected daily rate',
      'desired salary',
      'salary requirement',
      'salary requirements',
      'compensation expectation',
      'compensation expectations',
      'expected compensation',
      'desired compensation',
    ],
  },
  { key: 'notice_period', type: 'text', any: ['notice period', 'how much notice'] },
  {
    key: 'start_date',
    type: 'text',
    any: ['start date', 'when can you start', 'earliest start', 'available to start'],
  },
  { key: 'visa_status', type: 'text', any: ['visa status', 'current visa', 'immigration status'] },
  {
    key: 'cover_note',
    type: 'text',
    any: ['why do you want', 'why are you interested', 'cover letter'],
  },
  { key: 'pronouns', type: 'text', any: ['pronoun', 'pronouns'] },
  { key: 'gender', type: 'text', any: ['gender', 'gender identity'] },
  { key: 'ethnicity', type: 'text', any: ['ethnicity', 'ethnic', 'race', 'racial'] },
  { key: 'veteran_status', type: 'text', any: ['veteran', 'veterans'] },
  { key: 'disability_status', type: 'text', any: ['disability', 'disabled'] },
];

function haystacksFor(field) {
  return [
    field.ariaLabel,
    ...(field.ariaLabelledBy || []),
    field.label,
    field.name,
    field.id,
    field.placeholder,
  ]
    .map(normalizeForFuzzy)
    .filter(Boolean);
}

function mentionsQuestion(text, rule) {
  return rule.any.some((kw) => includesWord(text, normalizeForFuzzy(kw)));
}

/** Every screening question any cue mentions, in rule order. */
function questionRulesFor(field) {
  const haystacks = haystacksFor(field);
  return QUESTION_RULES.filter((rule) => haystacks.some((hay) => mentionsQuestion(hay, rule)));
}

/**
 * Which screening question a field asks, if any.
 * @returns {{key: string, type: string}|null}
 */
function mapFieldToQuestion(field) {
  if (!field) return null;
  const [rule] = questionRulesFor(field);
  return rule ? { key: rule.key, type: rule.type } : null;
}

// Eligibility is country-specific. Only these explicit country names/codes are
// recognized; unfamiliar countries stay for the human rather than guessing.
const AUTHORIZATION_COUNTRIES = [
  ['us', 'usa', 'u s', 'u s a', 'united states', 'united states of america'],
  ['gb', 'gbr', 'uk', 'u k', 'united kingdom', 'great britain'],
  ['ie', 'irl', 'ireland'],
  ['ca', 'can', 'canada'],
  ['au', 'aus', 'australia'],
  ['nz', 'nzl', 'new zealand'],
  ['in', 'ind', 'india'],
  ['de', 'deu', 'germany'],
  ['fr', 'fra', 'france'],
  ['nl', 'nld', 'netherlands'],
  ['sg', 'sgp', 'singapore'],
];

function authorizationCountry(value) {
  const name = normalizeForFuzzy(value);
  const group = AUTHORIZATION_COUNTRIES.find((aliases) => aliases.includes(name));
  return group ? group[0] : null;
}

// An exact, positive question grammar is intentional. Substring matching is
// enough to recognize/flag a question, never enough to decide its meaning.
// Unknown, inverted and compound wording is left for the candidate.
const RELOCATION_QUESTION_PATTERN =
  /^(?:are you )?(?:willing to relocate|open to relocation|able to relocate|open to relocating)$/;
const ELIGIBILITY_QUESTION_PATTERNS = {
  work_authorized: /^(?:are you (?:currently )?(?:legally )?(?:authorized|authorised|eligible) to work|do you (?:currently )?have (?:the )?(?:legal )?right to work|work authori[sz]ation) (?:in|for) (?:the )?(.+)$/,
  requires_sponsorship: /^(?:will you (?:now or in the future )?(?:require|need)|do you (?:currently )?(?:require|need)) (?:(?:visa|immigration|employment visa) )?sponsorship(?: for an employment visa)? (?:in|to work in) (?:the )?(.+)$/,
  visa_status: /^(?:current )?(?:visa|immigration) status (?:in|for) (?:the )?(.+)$/,
};

/** Label, ARIA and placeholder text, without a trailing "(required)". */
function visibleCues(field) {
  return [field.label, field.ariaLabel, ...(field.ariaLabelledBy || []), field.placeholder]
    .map((raw) => ({
      raw: raw || '',
      text: normalizeForFuzzy(raw).replace(
        /(?:^| )(?:(?:this )?(?:(?:field|question) )?is )?(?:required|optional)$/,
        ''
      ),
    }))
    .filter((cue) => cue.text);
}

/**
 * Recognised countries named in free text. Codes other than US/UK read as
 * ordinary words there ("in", "can", "CA" for California), so they are skipped.
 */
function countriesIn(raw) {
  const text = normalizeForFuzzy(raw);
  const codes = (raw || '').toString().replace(/\./g, '').match(/\b(?:USA?|UK|GB)\b/g) || [];
  const named = AUTHORIZATION_COUNTRIES.filter((aliases) =>
    aliases.some((name) => name.length > 3 && includesWord(text, name))
  ).map((aliases) => aliases[0]);
  return [...named, ...codes.map(authorizationCountry)];
}

/**
 * Eligibility and relocation: every visible cue must ask the same positive
 * question about the same country, or say nothing of substance. Surrounding
 * text may not name another country or explain an inverted yes/no.
 */
function eligibilityCuesAgree(field, key, country) {
  const pattern = ELIGIBILITY_QUESTION_PATTERNS[key];
  const rule = QUESTION_RULES.find((r) => r.key === key);
  let asked = false;
  for (const { text } of visibleCues(field)) {
    if (!pattern) {
      if (RELOCATION_QUESTION_PATTERN.test(text)) asked = true;
      else if (!isFiller(text)) return false;
      continue;
    }
    const match = pattern.exec(text);
    if (match) {
      if (!country || authorizationCountry(match[1]) !== country) return false;
      asked = true;
    } else if (mentionsQuestion(text, rule)) {
      // The same question with the country left out is not a contradiction.
      if (!pattern.test(`${text} in uk`)) return false;
    } else if (!isFiller(text)) {
      return false;
    }
  }
  const context = [field.description, ...(field.group || [])];
  if (context.some((t) => /\b(?:yes|no|not|never|without|unless|except|cannot)\b|n['\u2019]t\b/i.test(t || ''))) return false;
  const elsewhere = [...context, field.heading, ...(field.titles || [])].flatMap(countriesIn);
  return asked && (!pattern || elsewhere.every((c) => c === country));
}

// Notice period and start date are single facts, so every word of the prompt
// has to be understood; anything else may be a second question, a different
// unit, or a date from someone's employment history.
const AVAILABILITY_WORDS = {
  notice_period: new Set(
    `notice period are current currently employed do how much long need must required would with
    at from in employer company job role position week weeks`.split(/\s+/)
  ),
  start_date: new Set(
    `start date starting when are can could would earliest soonest possible approximate potential
    available availability work working begin be able desired preferred expected anticipated
    proposed ideal target new role position job with on in hired offered selected successful
    mm dd yy yyyy`.split(/\s+/)
  ),
};
// These make a start date about this application even inside a history section.
const FUTURE_START = /\b(?:earliest|soonest|availab\w+|desired|preferred|expected|anticipated|proposed|ideal|target|when (?:can|could|are|would) you)\b/;

function availabilityCuesAgree(field, key) {
  const cues = visibleCues(field);
  for (const { raw, text } of cues) {
    const single = raw.replace(/^\s*if\b[^,]*,/i, '');
    if (/[/&,;+|]|\s[-\u2013\u2014]\s|\b(?:and|or)\b/i.test(single.replace(/\b[mdy]+(?:\/[mdy]+)+\b/gi, ''))) return false;
    if (YES_NO_LEAD.test(text)) return false;
    // Digits only appear in placeholders such as "e.g. 2 weeks".
    const known = (w) => AVAILABILITY_WORDS[key].has(w) || w === 'state' || isFiller(w);
    if (!text.split(' ').every(known)) return false;
  }
  if (inSectionAboutSomeoneElse(field)) return false;
  const codes = [field.name, field.id].map(normalizeForFuzzy);
  if (key === 'notice_period' && codes.some((t) => /\b(?:days?|months?)\b/.test(t))) return false;
  if (key === 'start_date' && !cues.some((cue) => FUTURE_START.test(cue.text))) {
    const past = /\b(?:employment|experience|education|previous|current|company|employer|school|university)\b/;
    if (inHistorySection(field) || codes.some((t) => past.test(t))) return false;
  }
  return true;
}

const COVER_NOTE_QUESTION =
  /\b(?:cover letter|why do you want (?:to (?:work|join|be|become|apply)|this|the|a)|why are you interested)\b/;
const SECOND_QUESTION =
  /\?.*\?|\b(?:and|or|also|plus)\b.*\b(?:what|why|how|when|where|which|who|do|does|are|is|have|can|will|would)\b/s;

function coverNoteCuesAgree(field) {
  return visibleCues(field).every(({ raw, text }) => {
    if (isFiller(text)) return true;
    return (
      COVER_NOTE_QUESTION.test(text) &&
      !SECOND_QUESTION.test(normalize(raw)) &&
      !YES_NO_LEAD.test(text) &&
      !/\b(?:link|url|title|leave|leaving|changing|relocat\w+)\b/.test(text)
    );
  });
}

function demographicCuesAgree(field, key) {
  const rule = QUESTION_RULES.find((r) => r.key === key);
  const labels = visibleCues({ ...field, placeholder: '' });
  return (
    labels.every(({ text }) => mentionsQuestion(text, rule) || isFiller(text)) &&
    !visibleCues(field).some(({ raw }) => mentionsSomeoneElse(raw)) &&
    !inSectionAboutSomeoneElse(field)
  );
}

/**
 * A salary answer has its own currency and period. It is safe as qualified
 * text for a clear expectations prompt, never as a conversion or a numeric
 * amount for a question with different/ambiguous units.
 */
function salaryQuestionCanUseAnswer(field, answers) {
  const value = answers.salary_expectation;
  if (typeof value !== 'string') return false;
  const canonical = /^([A-Z]{3}) ((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?) per (year|month|day|hour)$/.exec(value);
  if (!canonical || !Number.isFinite(Number(canonical[2].replace(/,/g, '')))) return false;
  if (normalize(field.type) === 'number' || ['numeric', 'decimal'].includes(normalize(field.inputMode || field.inputmode))) return false;
  // Help text can set the unit too; the answer already states its own.
  if (/\p{Sc}|\b(?:[A-Z]{3}|(?:hour|day|dai|week|month|year)(?:ly)?|annual(?:ly)?|euros?|dollars?|pounds?|numbers?|digits|numeric|net|current)\b/u.test(field.description || '')) {
    return false;
  }
  const signals = visibleCues(field);
  const expectedPattern = /^(?:what (?:are|is) (?:your )?|please (?:state|provide|enter) (?:your )?|your )?(?:(?:salary|compensation) (?:expectations?|requirements?)|(?:expected|desired) (?:(annual|yearly|monthly|daily|hourly) )?(?:salary|compensation|pay|rate))(?: (.*))?$/;
  // An anchored positive expectations question deliberately excludes current,
  // historical, minimum, negated and compound questions.
  if (!signals.length || !expectedPattern.test(signals[0].text)) return false;
  const periods = {
    year: 'year', yearly: 'year', annual: 'year', annually: 'year', annum: 'year',
    month: 'month', monthly: 'month',
    day: 'day', daily: 'day',
    hour: 'hour', hourly: 'hour', hr: 'hour',
  };
  const currencies = new Set();
  const units = new Set();
  for (const { raw, text: question } of signals) {
    // Any descriptor may add restrictions: a generic visible label must not
    // hide a conflicting ARIA label or a numeric/currency/unit placeholder.
    if (/\p{Sc}/u.test(raw)) return false;
    const expected = expectedPattern.exec(question);
    const context = expected ? [expected[1], expected[2]].filter(Boolean).join(' ') : question;
    for (const token of context.split(' ').filter(Boolean)) {
      if (['in', 'per', 'a', 'an', 'currency'].includes(token)) continue;
      if (Object.prototype.hasOwnProperty.call(periods, token)) {
        units.add(periods[token]);
      } else if (/^[a-z]{3}$/.test(token) && !['not', 'net', 'tax', 'min', 'max', 'and', 'all', 'any', 'for', 'the', 'you', 'our', 'pay', 'ote'].includes(token)) {
        currencies.add(token.toUpperCase());
      } else {
        return false;
      }
    }
  }
  return currencies.size <= 1 && units.size <= 1 &&
    (!currencies.size || currencies.has(canonical[1])) &&
    (!units.size || units.has(canonical[3]));
}

/**
 * Whether the saved answer fits what the field actually asks. The visible text
 * decides, never a name/id such as "work_authorized" that omits its country or
 * reverses the visible question's polarity.
 */
function questionCanUseAnswer(field, key, answers) {
  // A field declared as an address, birthday, email... is not this question.
  const declared = parseAutocomplete(field.autocomplete);
  if (declared && !(key === 'gender' && declared.field === 'sex')) return false;
  if (['email', 'tel', 'url'].includes(normalize(field.type))) return false;
  // Two different questions in one field cannot both be answered.
  if (questionRulesFor(field).length > 1) return false;
  if (key === 'salary_expectation') return salaryQuestionCanUseAnswer(field, answers);
  if (key === 'willing_to_relocate' || ELIGIBILITY_QUESTION_PATTERNS[key]) {
    return eligibilityCuesAgree(field, key, authorizationCountry(answers[AUTHORIZATION_COUNTRY_KEY]));
  }
  if (AVAILABILITY_WORDS[key]) return availabilityCuesAgree(field, key);
  if (key === 'cover_note') return coverNoteCuesAgree(field);
  return demographicCuesAgree(field, key);
}

/**
 * The candidate's answer to a question field, or null to leave it blank.
 * @returns {{key: string, type: 'boolean'|'text', value: boolean|string}|null}
 */
function answerFor(field, profile) {
  const question = mapFieldToQuestion(field);
  if (!question || !profile || !profile.answers) return null;
  const answers = profile.answers;
  if (DEMOGRAPHIC_ANSWER_KEYS.includes(question.key) && answers[CONSENT_KEY] !== true) {
    return null;
  }
  if (!questionCanUseAnswer(field, question.key, answers)) return null;
  const value = answers[question.key];
  if (question.type === 'boolean') {
    return typeof value === 'boolean' ? { key: question.key, type: 'boolean', value } : null;
  }
  if (typeof value !== 'string' || value.trim() === '') return null;
  return { key: question.key, type: 'text', value };
}

/**
 * Decide what a field is: a screening question (answered or not) or an
 * identity field. Questions win, so "Are you authorized to work in this
 * location?" is never filled with the candidate's city. `manual` is an
 * identity-like field whose meaning is not safely the candidate's own.
 * @returns {{kind: 'question', key: string, answer: object|null}|
 *           {kind: 'profile', key: string, value: string|null}|
 *           {kind: 'manual'}|null}
 */
function classifyField(field, profile) {
  const question = mapFieldToQuestion(field);
  if (question) {
    return { kind: 'question', key: question.key, answer: answerFor(field, profile) };
  }
  if (!field) return null;
  const { recognized, key } = resolveIdentity(field);
  if (!key) return recognized ? { kind: 'manual' } : null;
  return { kind: 'profile', key, value: fillValueFor(field, profile) };
}

const NO_PREFIXES = ['no', 'false', 'i am not', 'i do not', 'i don t', 'i will not', 'i won t'];
const YES_PREFIXES = ['yes', 'true', 'i am', 'i do', 'i will'];

function startsWithPhrase(text, phrase) {
  return text === phrase || text.startsWith(phrase + ' ');
}

// Declining or not knowing is an answer, but it is neither yes nor no.
const NON_COMMITTAL =
  /\b(?:not sure|unsure|don t know|do not know|prefer not|choose not|decline|not (?:wish|want|specified|to (?:say|answer|disclose)))\b/;

/** 'yes' | 'no' | null for one option's text. Negatives are checked first. */
function optionPolarity(text) {
  const t = normalizeForFuzzy(text);
  if (!t || NON_COMMITTAL.test(t)) return null;
  if (NO_PREFIXES.some((p) => startsWithPhrase(t, p))) return 'no';
  if (YES_PREFIXES.some((p) => startsWithPhrase(t, p))) return 'yes';
  return null;
}

/**
 * Index of the option meaning yes/no, or -1 (then the human answers). Several
 * candidates ("Yes, with sponsorship" / "Yes, without") ask something more.
 */
function matchOptionForBoolean(optionTexts, value) {
  const wanted = value ? 'yes' : 'no';
  const plain = optionTexts.findIndex((text) => normalizeForFuzzy(text) === wanted);
  if (plain >= 0) return plain;
  const matches = optionTexts.map((text) => optionPolarity(text) === wanted);
  return matches.indexOf(true) === matches.lastIndexOf(true) ? matches.indexOf(true) : -1;
}

/** Index of the option equal to a text answer (exact, normalized), or -1. */
function matchOptionForText(optionTexts, value) {
  const wanted = normalizeForFuzzy(value);
  if (!wanted) return -1;
  return optionTexts.findIndex((text) => normalizeForFuzzy(text) === wanted);
}

/**
 * Is this <option> a prompt ("Select...") rather than an answer? `value=""` does
 * not decide it: forms also ship a real "No" with an empty value. When in doubt
 * it is an answer, because overwriting a choice is worse than leaving a blank.
 * @param {{text: string, value: string, first: boolean, disabled: boolean, hidden: boolean,
 *   question: string}} option - `question` is the label of the select itself
 */
function isPlaceholderOption({ text, value, first, disabled, hidden, question }) {
  const t = normalizeForFuzzy(text);
  if (!t) return true; // blank or punctuation only, e.g. "--"
  if (/^(?:none|nothing|not|no option) (?:selected|chosen)$|^no selection$|^yes (?:or )?no$/.test(t)) return true;
  if (NON_COMMITTAL.test(t) || optionPolarity(t)) return false;
  if (/^(?:please )?(?:select|choose|pick)\b/.test(t)) return true;
  // Any other wording, in any language, only by structure: the select's own label
  // repeated, or a disabled option, which the person cannot have picked.
  if (first && value === '' && t === normalizeForFuzzy(question)) return true;
  return Boolean(first && disabled && (hidden || value === ''));
}

// ---------------------------------------------------------------------------
// Resume attachment
// ---------------------------------------------------------------------------

// 2 MB of PDF as base64 (mirrors core/apply.py MAX_RESUME_BYTES).
const MAX_RESUME_B64 = Math.ceil((2 * 1024 * 1024) / 3) * 4;

/** Is this file input the resume upload (not a cover letter / transcript)? */
function isResumeField(field) {
  if (!field) return false;
  const haystacks = haystacksFor(field);
  if (haystacks.some((h) => includesWord(h, 'cover letter'))) return false;
  return haystacks.some((h) =>
    ['resume', 'cv', 'curriculum vitae'].some((kw) => includesWord(h, kw))
  );
}

/**
 * Validate an exported `resume` block. Returns a clean copy or null; never
 * throws, so a bad import can't break the popup or the page.
 */
function validateResume(resume) {
  if (!resume || typeof resume !== 'object' || Array.isArray(resume)) return null;
  const { filename, mime, data_b64: data } = resume;
  if (mime !== 'application/pdf') return null;
  if (typeof data !== 'string' || data.length === 0 || data.length > MAX_RESUME_B64) return null;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(data)) return null;
  // Padded base64 (what core/apply.py exports) is always a whole number of
  // 4-char groups; anything else makes atob() throw during the fill.
  if (data.length % 4 !== 0) return null;
  if (!data.startsWith('JVBER')) return null; // base64 of "%PDF"
  const name = typeof filename === 'string' ? filename.replace(/[^\w.-]/g, '') : '';
  return {
    filename: /\.pdf$/i.test(name) ? name : 'resume.pdf',
    mime,
    data_b64: data,
  };
}

/** Decode a validated resume to bytes for a File, or null. */
function decodeResume(resume) {
  const clean = validateResume(resume);
  if (!clean) return null;
  let binary;
  try {
    binary = atob(clean.data_b64);
  } catch (_err) {
    return null; // a bad attachment is dropped, never allowed to abort the fill
  }
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return { filename: clean.filename, mime: clean.mime, bytes };
}

const api = {
  parseAutocomplete,
  mapFieldToProfileKey,
  fillValueFor,
  mapFieldToQuestion,
  answerFor,
  classifyField,
  matchOptionForBoolean,
  matchOptionForText,
  isPlaceholderOption,
  isResumeField,
  validateResume,
  decodeResume,
  PROFILE_KEYS,
  QUESTION_RULES,
  BOOLEAN_ANSWER_KEYS,
  TEXT_ANSWER_KEYS,
  DEMOGRAPHIC_ANSWER_KEYS,
  CONSENT_KEY,
  AUTHORIZATION_COUNTRY_KEY,
  MAX_RESUME_B64,
};

// Work both as a CommonJS module (node --test) and a browser global.
if (typeof module !== 'undefined' && module.exports) {
  module.exports = api;
}
if (typeof globalThis !== 'undefined') {
  globalThis.CareerAgentFieldMapping = api;
}
