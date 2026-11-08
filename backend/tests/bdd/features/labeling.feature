@labeling
Feature: Manual labeling
  Saving annotations replaces everything previously drawn on the image.

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"
    And the project has the classes "cat, dog"
    And the project has an image "a.png" of 200x100

  # REQ: REQ-LBL-001
  Scenario: Drawing a box stores it
    When I draw a "cat" box at 20,10 sized 100x50
    Then the response status is 200
    And the image has 1 annotations
    And the first annotation is the box 20,10 sized 100x50
    And the image list reports 1 annotations for "a.png"

  # REQ: REQ-LBL-001
  Scenario: Saving again replaces the previous annotations
    Given I draw a "cat" box at 20,10 sized 100x50
    When I save these boxes
      | class | x | y | w  | h  |
      | dog   | 1 | 2 | 30 | 20 |
      | cat   | 5 | 5 | 10 | 10 |
    Then the image has 2 annotations
    When I clear all boxes
    Then the image has 0 annotations

  # REQ: REQ-LBL-002
  Scenario: Boxes sticking out of the image are clamped
    When I draw a "cat" box at -10,-10 sized 50x50
    Then the first annotation is the box 0,0 sized 40x40
    When I draw a "cat" box at 150,50 sized 100x100
    Then the first annotation is the box 150,50 sized 50x50

  # REQ: REQ-LBL-002, REQ-SEC-001
  Scenario Outline: Degenerate or outside boxes are rejected
    When I draw a "cat" box at <x>,<y> sized <w>x<h>
    Then the response status is 422

    Examples:
      | x   | y   | w  | h  |
      | 500 | 500 | 10 | 10 |
      | 1   | 1   | 0  | 10 |
      | -50 | -50 | 10 | 10 |

  # REQ: REQ-LBL-002
  Scenario: Unknown classes are rejected
    When I draw a box with an unknown class
    Then the response status is 422
    And the error detail is "unknown class_id 99999"
    And the image has 0 annotations
