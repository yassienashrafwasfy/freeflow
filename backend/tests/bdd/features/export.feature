@export
Feature: Dataset export
  A labeled project downloads as a zip in COCO, YOLO or Pascal VOC layout.

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"
    And the project has the classes "cat, dog"
    And the project has an image "a.png" of 200x100
    And I draw a "cat" box at 20,10 sized 100x50
    And the project has an image "b.png" of 200x100

  # REQ: REQ-EXP-001
  Scenario: COCO export
    When I export the project as "coco"
    Then the response status is 200
    And the archive contains "annotations.json, images/a.png, images/b.png"
    And the COCO bbox of the first annotation is "[20, 10, 100, 50]"
    And the COCO categories are "cat, dog"

  # REQ: REQ-EXP-002
  Scenario: YOLO export
    When I export the project as "yolo"
    Then the archive contains "classes.txt, labels/a.txt, labels/b.txt, images/a.png"
    And the archive file "classes.txt" reads "cat\ndog\n"
    And the archive file "labels/a.txt" reads "0 0.350000 0.350000 0.500000 0.500000"
    And the archive file "labels/b.txt" is empty

  # REQ: REQ-EXP-003
  Scenario: Pascal VOC export
    When I export the project as "voc"
    Then the archive contains "annotations/a.xml, annotations/b.xml"
    And the archive file "annotations/a.xml" contains "<xmin>20</xmin>"

  # REQ: REQ-EXP-004
  Scenario: Unknown formats are rejected
    When I export the project as "bogus"
    Then the response status is 422

  # REQ: REQ-EXP-005
  Scenario: Images that share a filename are both exported
    Given the project has an image "a.png" of 200x100
    When I export the project as "coco"
    Then the archive contains "images/a.png, images/a-2.png, images/b.png"
    And the archive file "annotations.json" contains "a-2.png"

  # REQ: REQ-NATIVE-001
  Scenario Outline: Exports are the same with the Rust accelerator on and off
    Given the Rust accelerator is "<mode>"
    When I export the project as "<format>"
    Then the response status is 200
    And the "<format>" export is the same with the accelerator on and off

    Examples:
      | mode | format |
      | off  | coco   |
      | on   | coco   |
      | off  | yolo   |
      | on   | yolo   |
      | off  | voc    |
      | on   | voc    |
