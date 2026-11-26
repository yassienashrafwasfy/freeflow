@uploads
Feature: Direct uploads, download URLs and thumbnails
  Image bytes travel between the browser and object storage on short-lived presigned
  URLs; the API only signs them and verifies what arrived.

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"

  # REQ: REQ-IMG-004
  Scenario: Files are uploaded straight to storage and then verified
    Given I prepare the image files "cat.png, dog.png"
    When I request upload URLs for the prepared files
    Then the response status is 201
    And every upload URL expires in 900 seconds
    When I send each prepared file to its URL
    And I complete the uploads
    Then the response status is 200
    And the report says "cat.png" is "ready"
    And the report says "dog.png" is "ready"
    And the image list shows "cat.png" as 200x100
    And the project has 2 images

  # REQ: REQ-IMG-004, REQ-SEC-003
  Scenario Outline: Upload requests that break the rules are refused
    When I request an upload URL for "<name>" of type "<type>" and <size> bytes
    Then the response status is <status>
    And the project has 0 images

    Examples:
      | name       | type           | size     | status |
      | cat.png    | image/png      | 1000     | 201    |
      | cat.png    | text/html      | 1000     | 422    |
      | cat.png    | image/svg+xml  | 1000     | 422    |
      | ../cat.png | image/png      | 1000     | 422    |
      | cat.png    | image/png      | 0        | 422    |
      | cat.png    | image/png      | 99999999 | 413    |

  # REQ: REQ-IMG-004, REQ-SEC-003
  Scenario: Storage refuses a body that is not what was announced
    Given I prepare the image files "cat.png"
    When I request upload URLs for the prepared files
    Then sending "cat.png" with one extra byte is refused with 403
    And sending "cat.png" as "text/html" is refused with 403

  # REQ: REQ-IMG-005
  Scenario: A broken file does not fail the others
    Given I prepare the image files "cat.png"
    And I prepare the broken file "bad.png"
    When I request upload URLs for the prepared files
    And I send each prepared file to its URL
    And I complete the uploads
    Then the report says "cat.png" is "ready"
    And the report says "bad.png" is "failed" with "not a valid image"
    And the project has 1 images

  # REQ: REQ-IMG-005
  Scenario: A file that is already in the project is skipped and reported
    Given I prepare the image files "cat.png"
    And I upload and complete the prepared files
    And I prepare the file "copy.png" with the same bytes as "cat.png"
    When I request upload URLs for the prepared files
    And I send each prepared file to its URL
    And I complete the uploads
    Then the report says "copy.png" is a duplicate of "cat.png"
    And the project has 1 images

  # REQ: REQ-IMG-005
  Scenario: Completing before the bytes arrived is pending, then works
    Given I prepare the image files "cat.png"
    When I request upload URLs for the prepared files
    And I complete the uploads
    Then the report says "cat.png" is "pending"
    And the project has 0 images
    When I send each prepared file to its URL
    And I complete the uploads
    Then the report says "cat.png" is "ready"

  # REQ: REQ-IMG-005
  Scenario: Completing twice is safe
    Given I prepare the image files "cat.png, dog.png"
    And I upload and complete the prepared files
    When I complete the uploads
    Then the response status is 200
    And the report says "cat.png" is "ready"
    And the report says "dog.png" is "ready"
    And the project has 2 images

  # REQ: REQ-IMG-003
  Scenario: An image is downloaded from its presigned URL
    Given the project has an image "a.png" of 200x100
    When I ask for the download URLs of "a.png"
    Then the response status is 200
    And the original URL serves the PNG bytes
    And the original URL stops working after it expires

  # REQ: REQ-IMG-006
  Scenario: Every image gets a thumbnail no larger than 256 pixels
    Given the project has an image "wide.png" of 1000x400
    And the image list shows no thumbnail for "wide.png"
    When the thumbnails are generated
    Then the image list shows a thumbnail for "wide.png"
    And the thumbnail of "wide.png" is a WebP image of 256x102

  # REQ: REQ-IMG-006
  Scenario: A thumbnail that cannot be made does not break the image
    Given the project has an image "a.png" of 200x100
    And the stored bytes of "a.png" are corrupted
    When the thumbnails are generated
    Then the image list shows no thumbnail for "a.png"
    And the thumbnail status of "a.png" is "failed"
    And the image list shows "a.png" as 200x100
