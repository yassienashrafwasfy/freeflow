@auth
Feature: Authentication
  Users create an account and log in to get a bearer token.

  Scenario: Register, log in and read my profile
    When I register with email "ann@x.co" and password "pw-12345678"
    Then the response status is 201
    And the response never contains the password
    When I log in with email "ann@x.co" and password "pw-12345678"
    Then I receive an access token
    When I request my profile
    Then the profile email is "ann@x.co"

  Scenario: Emails are case-insensitive
    Given a registered user "Bob@X.co"
    When I log in with email "bob@x.co" and password "pw-12345678"
    Then the response status is 200

  Scenario: Registering the same email twice is rejected
    Given a registered user "ann@x.co"
    When I register with email "ann@x.co" and password "pw-12345678"
    Then the response status is 409
    And the error detail is "email already registered"

  Scenario: Wrong password is rejected
    Given a registered user "ann@x.co"
    When I log in with email "ann@x.co" and password "wrong-password"
    Then the response status is 401
    And the error detail is "invalid credentials"

  Scenario: Unknown user is rejected
    When I log in with email "ghost@x.co" and password "pw-12345678"
    Then the response status is 401

  Scenario: Too-short passwords are rejected
    When I register with email "ann@x.co" and password "short"
    Then the response status is 422

  Scenario Outline: Protected routes reject bad credentials
    When I request my profile with the header "<header>"
    Then the response status is 401
    And the error detail is "invalid or missing token"

    Examples:
      | header           |
      | Bearer not-a-jwt |
      | Basic abc        |
      | Bearer           |

  Scenario: Anonymous users cannot list projects
    When I list projects without logging in
    Then the response status is 401
