@images
Feature: Uploading images

  Background:
    Given I am logged in as "ann@x.co"
    And I have a project "Pets"

  # REQ: REQ-IMG-001, REQ-IMG-002
  Scenario: A valid image is stored with its dimensions
    When I upload an image "cat.png" of 200x100
    Then the response status is 201
    And the image list shows "cat.png" as 200x100
    And downloading "cat.png" returns the original bytes

  # REQ: REQ-IMG-001, REQ-SEC-001
  Scenario: A non-image file is rejected and nothing is stored
    When I upload a text file named "notes.txt" as an image
    Then the response status is 400
    And the error detail is "notes.txt is not a valid image"
    And the project has 0 images
