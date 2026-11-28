@versions
Feature: Dataset versions
  A version freezes the project (images, boxes, classes and the train/val/test
  split), is built in the background by a worker and never changes afterwards.

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"
    And the project has the classes "cat"
    And the project has 10 textured images with a box each

  # REQ: REQ-VER-001
  Scenario: Creating a version queues a background build
    When I create a version named "first"
    Then the response status is 202
    And the version is "pending"
    And the version is number 1
    And the version records its seed

  # REQ: REQ-VER-001
  Scenario: The worker builds the version and reports what it holds
    When I create a version named "first"
    And the worker builds the queued versions
    Then the version is "ready"
    And the version holds 10 images
    And the version holds 10 annotations

  # REQ: REQ-VER-001
  Scenario: Version numbers increase per project
    When I create a version named "first"
    And I create a version named "second"
    Then the version is number 2

  # REQ: REQ-VER-004
  Scenario: A version that is not built yet has no image list
    When I create a version named "first"
    And I list the version's images
    Then the response status is 409

  # REQ: REQ-VER-004
  Scenario: A ready version lists its images
    When I create a version named "first"
    And the worker builds the queued versions
    And I list the version's images
    Then the response status is 200

  # REQ: REQ-VER-002
  Scenario: Editing the project afterwards does not change a version
    When I create a version named "first"
    And the worker builds the queued versions
    And I clear the boxes of every image
    Then the version holds 10 images
    And the version holds 10 annotations

  # REQ: REQ-VER-002
  Scenario: Editing the project before the build does not change the version either
    When I create a version named "first"
    And I clear the boxes of every image
    And the worker builds the queued versions
    Then the version holds 10 annotations

  # REQ: REQ-SPLIT-002, REQ-VER-005
  Scenario: The same seed gives the same split and the same images
    When I create a version named "a" with config {"splits": {"seed": 7}}
    And I create a version named "b" with config {"splits": {"seed": 7}}
    And the worker builds the queued versions
    Then the two versions have the same images in the same splits

  # REQ: REQ-PRE-001
  Scenario: Preprocessing resizes every image of every split
    When I create a version named "small" with config {"preprocessing": {"resize": {"mode": "stretch", "width": 32, "height": 24}}}
    And the worker builds the queued versions
    Then every image of the version is 32x24

  # REQ: REQ-AUG-001
  Scenario: Augmentation adds copies of training images only
    When I create a version named "aug" with config {"splits": {"seed": 1}, "augmentation": {"copies_per_image": 2, "steps": [{"type": "brightness", "limit": 0.4, "probability": 1}]}}
    And the worker builds the queued versions
    Then the version has 14 augmented images
    And the version has 10 original images
    And augmented images appear only in the train split

  # REQ: REQ-VER-006
  Scenario: A config that does not add up is rejected
    When I create a version named "bad" with config {"splits": {"train": 0.5, "val": 0.2, "test": 0.2}}
    Then the response status is 422

  # REQ: REQ-VER-003
  Scenario: A version can be deleted
    When I create a version named "first"
    And the worker builds the queued versions
    And I delete the version
    Then the response status is 204
    And the version no longer exists

  # REQ: REQ-EXP-006
  Scenario: A version cannot be exported before it is built
    When I create a version named "first"
    And I export the version as "coco"
    Then the response status is 409

  # REQ: REQ-EXP-006
  Scenario Outline: A ready version exports with split folders and the same bytes every time
    When I create a version named "first" with config {"splits": {"seed": 3}}
    And the worker builds the queued versions
    And I export the version as "<format>"
    And I export the version as "<format>"
    Then the response status is 200
    And the two exports contain identical files
    And the export has a "train" folder

    Examples:
      | format |
      | coco   |
      | yolo   |
      | voc    |
