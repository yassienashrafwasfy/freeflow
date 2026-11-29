@privacy
Feature: Per-user privacy
  Users only ever see their own data; foreign resources look nonexistent.

  Background:
    Given a registered user "eve@x.co"
    And I am logged in as "ann@x.co"
    And I have a project "Secret"
    And the project has the classes "cat"
    And the project has an image "a.png" of 200x100
    And I have built a dataset version

  # REQ: REQ-PRIV-001, REQ-PROJ-001
  Scenario: Other users do not see my projects
    Then "eve@x.co" sees no projects
    And "ann@x.co" sees 1 project

  # REQ: REQ-PRIV-001
  Scenario Outline: Other users cannot touch my resources
    When "eve@x.co" tries to <action>
    Then the response status is 404

    Examples:
      | action                       |
      | list the project's classes   |
      | list the project's images    |
      | download the image           |
      | get the image's download URLs |
      | request upload URLs          |
      | complete uploads             |
      | read the annotations         |
      | overwrite the annotations    |
      | export the project           |
      | import a dataset             |
      | add a class                  |
      | assign the image to a split  |
      | bulk assign splits           |
      | read the split counts        |
      | create a version             |
      | list the versions            |
      | read the version             |
      | list the version's images    |
      | export the version           |
      | delete the version           |
