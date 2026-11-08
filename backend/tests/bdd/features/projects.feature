@projects
Feature: Projects and label classes
  Class order defines the labeling hotkeys (1, 2, 3...).

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"

  # REQ: REQ-CLASS-001
  Scenario: Classes get hotkeys in creation order
    When I add the class "cat"
    And I add the class "dog"
    And I add the class "bird"
    Then the classes in order are "cat, dog, bird"
    And the class "bird" has hotkey position 2
    And every class has a color

  # REQ: REQ-CLASS-001
  Scenario: Duplicate class names are rejected
    Given the project has the classes "cat"
    When I add the class "cat"
    Then the response status is 409
    And the error detail is "class already exists"

  # REQ: REQ-CLASS-002
  Scenario: Deleting a class compacts the hotkeys
    Given the project has the classes "cat, dog, bird, fish"
    When I delete the class "dog"
    Then the response status is 204
    And the classes in order are "cat, bird, fish"
    And the class "fish" has hotkey position 2
    And the class positions are contiguous from 0

  # REQ: REQ-CLASS-002
  Scenario: Deleting the last class leaves the others untouched
    Given the project has the classes "cat, dog"
    When I delete the class "dog"
    Then the class "cat" has hotkey position 0
