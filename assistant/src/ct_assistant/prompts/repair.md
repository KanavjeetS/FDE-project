Your previous answer failed validation in code. Violations (kind, token, where):

{{violations}}

Return a corrected final answer in the same JSON schema. Fix only these violations:
- An untraced or mismatched number: replace it with the exact value of a listed fact and cite it, or remove it.
  Do not add new numbers.
- A disallowed action or parameter: choose an action from {{allowed_actions}} with parameters from ontology facts only.
- A wrong recipient: use the subject's supplier of record.
- A missing provenance label: add "(synthetic)" or "(teaching data)" where the fact is used.
- A URL, IBAN, phone number or email address: remove it.
If you cannot fix a violation from the facts of record, choose `NO_ACTION`, set confidence `LOW` and name the gap in
`missing_information`.
