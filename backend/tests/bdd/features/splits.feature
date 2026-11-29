@splits
Feature: Train, validation and test splits
  Images can be assigned to train, val or test by hand (one at a time or in bulk) and
  an import keeps the train/valid/test folder each image was in.

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"
    And the project has an image "a.png" of 200x100
    And the project has an image "b.png" of 200x100
    And the project has an image "c.png" of 200x100

  # REQ: REQ-SPLIT-001
  Scenario: A new image is unassigned
    Then the split counts are train 0, val 0, test 0, unassigned 3

  # REQ: REQ-SPLIT-001
  Scenario: One image can be assigned and cleared
    When I assign the image "a.png" to the split "val"
    Then the response status is 200
    And the split of "a.png" is "val"
    When I clear the split of the image "a.png"
    Then the split of "a.png" is unassigned

  # REQ: REQ-SPLIT-001
  Scenario: Many images are assigned in one request
    When I bulk assign "a.png" to train, "b.png" to val and "c.png" to test
    Then the response status is 200
    And the split counts are train 1, val 1, test 1, unassigned 0
    And the split of "b.png" is "val"

  # REQ: REQ-SPLIT-001
  Scenario: A bulk assignment that names an image twice changes nothing
    When I bulk assign "a.png" to train and to val
    Then the response status is 422
    And the split counts are train 0, val 0, test 0, unassigned 3

  # REQ: REQ-SPLIT-001
  Scenario: An unknown split name is rejected
    When I assign the image "a.png" to the split "dev"
    Then the response status is 422

  # REQ: REQ-SPLIT-003
  Scenario Outline: An import keeps the split folders of the dataset
    Given I have a project "Imported"
    When I import the "<layout>" sample dataset as "<format>"
    Then the response status is 201
    And the split counts are train 1, val 1, test 1, unassigned 0

    Examples:
      | layout            | format |
      | yolo-train-images | yolo   |
      | coco-split-jsons  | coco   |
