@importing
Feature: Dataset import
  An existing COCO, YOLO or Pascal VOC dataset in a zip becomes images, classes and boxes.
  Imports are all-or-nothing: either everything is valid or nothing is written.

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"

  # REQ: REQ-IMP-001
  Scenario Outline: COCO archives import in every supported layout
    When I import the "<layout>" sample dataset as "coco"
    Then the response status is 201
    And the import reports 3 images, 3 annotations and 0 clamped boxes
    And the classes in order are "cat, dog"
    And the project has 3 images

    Examples:
      | layout           |
      | coco-exporter    |
      | coco-split-jsons |
      | coco-roboflow    |
      | coco-2017        |

  # REQ: REQ-IMP-002
  Scenario Outline: YOLO archives import in every supported layout
    When I import the "<layout>" sample dataset as "yolo"
    Then the response status is 201
    And the import reports 3 images, 3 annotations and 0 clamped boxes
    And the classes in order are "cat, dog"
    And the project has 3 images

    Examples:
      | layout            |
      | yolo-exporter     |
      | yolo-images-train |
      | yolo-train-images |
      | yolo-wrapped      |
      | yolo-flat         |

  # REQ: REQ-IMP-003
  Scenario Outline: Pascal VOC archives import in every supported layout
    When I import the "<layout>" sample dataset as "voc"
    Then the response status is 201
    And the import reports 3 images, 3 annotations and 0 clamped boxes
    And the classes in order are "cat, dog"
    And the project has 3 images

    Examples:
      | layout         |
      | voc-exporter   |
      | voc-standard   |
      | voc-train-dirs |

  # REQ: REQ-NATIVE-001
  Scenario Outline: Imports report the same with the Rust accelerator on and off
    Given the Rust accelerator is "<mode>"
    When I import the "<layout>" sample dataset as "<format>"
    Then the response status is 201
    And the import reports 3 images, 3 annotations and 0 clamped boxes
    And the classes in order are "cat, dog"

    Examples:
      | mode | layout        | format |
      | off  | coco-exporter | coco   |
      | on   | coco-exporter | coco   |
      | off  | yolo-exporter | yolo   |
      | on   | yolo-exporter | yolo   |
      | off  | voc-standard  | voc    |
      | on   | voc-standard  | voc    |

  # REQ: REQ-IMP-004
  Scenario Outline: Export, import and export again gives the same files
    Given I import the "<layout>" sample dataset as "<format>"
    When I copy the project into a new project "Copy" through a "<format>" export and import
    Then the two exports contain identical files

    Examples:
      | layout        | format |
      | coco-exporter | coco   |
      | yolo-exporter | yolo   |
      | voc-exporter  | voc    |

  # REQ: REQ-IMP-005
  Scenario: Existing classes are reused and new ones appended
    Given the project has the classes "dog"
    When I import the "yolo-exporter" sample dataset as "yolo"
    Then the import created the classes "cat"
    And the classes in order are "dog, cat"

  # REQ: REQ-IMP-006
  Scenario: Images already in the project are skipped as duplicates
    Given I import the "yolo-exporter" sample dataset as "yolo"
    When I import the "yolo-exporter" sample dataset as "yolo"
    Then the response status is 201
    And the import reports 0 images, 0 annotations and 0 clamped boxes
    And the import skipped 3 duplicate images
    And the project has 3 images

  # REQ: REQ-IMP-007
  Scenario: Invalid datasets are rejected whole, with every problem listed
    When I import a YOLO archive with several invalid labels
    Then the response status is 422
    And the problems include "class index 7" in "labels/a.txt" at "line 2"
    And the problems include "positive" in "labels/a.txt" at "line 3"
    And the problems include "no matching image" in "labels/ghost.txt"
    And the project has 0 images
    And the project has no classes

  # REQ: REQ-IMP-008
  Scenario: Boxes partly outside the image are clamped and counted
    When I import a YOLO archive with a box spilling over the image edge
    Then the response status is 201
    And the import reports 1 images, 1 annotations and 1 clamped boxes
    And the image has 1 annotations
    And the first annotation is the box 0,0 sized 40x20

  # REQ: REQ-OPS-011
  Scenario: A storage failure during an import leaves no images, no classes and no objects
    Given object storage rejects every write after the first one
    When I import the "yolo-exporter" sample dataset as "yolo" and storage fails midway
    Then the import fails with a storage error
    And the project has 0 images
    And the project has no classes
    And no image objects are left in object storage
